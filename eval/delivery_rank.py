"""Reproduce the delivery-strength experiment on a disposable GPU. Public data only.

Run in an empty scratch folder containing this script, prosody.js and yin.js.
The script downloads the benchmark inputs into that folder. It only prints results.
"""

import hashlib
import io
import json
import re
import subprocess
import tarfile
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import requests
import soundfile as sf
import torch
from scipy.signal import resample_poly
from torch.nn.functional import softplus
from transformers import Wav2Vec2Model


def fetch(name, url, digest):
    path = Path(name)
    if not path.exists():
        with requests.get(url, timeout=120, stream=True) as resp:
            resp.raise_for_status()
            with path.open("xb") as out:
                for part in resp.iter_content(2**20):
                    out.write(part)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"Unexpected checksum for {name}")


hf = "https://huggingface.co/"
base = hf + "facebook/wav2vec2-base/resolve/0b5b8e868dd84f03fd87d01f9c4ff0f080fecfe8/"
inputs = [
    (
        "speech.tar.gz",
        hf
        + "datasets/myleslinder/crema-d/resolve/8a11ae8cb89df0d49a85ab0a64410a9f354c11e4/data/crema_d.tar.gz",
        "87b9dcce1fdcad68f8769201e047b505ff31cb38c782a6757aa2fb59c31e5590",
    ),
    (
        "external.zip",
        "https://zenodo.org/records/1188976/files/Audio_Speech_Actors_01-24.zip?download=1",
        "5d208e01632cc3e5242106fa2af3273e6dc5239fb8143131979ac74c4aa40657",
    ),
    (
        "config.json",
        base + "config.json",
        "4937977e24d12d1bba70cdce8709c3c04807a8e4ae8ddac4229c48c436ae99ae",
    ),
    (
        "pytorch_model.bin",
        base + "pytorch_model.bin",
        "3249fe98bfc62fcbc26067f724716a6ec49d12c4728a2af1df659013905dff21",
    ),
]


def audio(data):
    x, rate = sf.read(io.BytesIO(data), dtype="float32")
    if x.ndim == 2:
        x = x.mean(axis=1)
    if rate != 16000:
        x = resample_poly(x, 16000, rate)
    return x.astype("<f4")


def read_pairs():
    pairs = defaultdict(dict)
    with tarfile.open("speech.tar.gz", "r:gz") as archive:
        for member in archive:
            m = re.fullmatch(r"(\d{4})_([A-Z]+)_([A-Z]+)_(HI|LO)\.wav", Path(member.name).name)
            if m and member.isfile():
                actor, text, style, intensity = m.groups()
                pairs["train" if int(actor) <= 1065 else "test", actor, text, style][intensity == "HI"] = (
                    audio(archive.extractfile(member).read())
                )
    with zipfile.ZipFile("external.zip") as archive:
        for member in archive.namelist():
            if not re.fullmatch(r"03-01-\d\d-0[12]-0[12]-0[12]-\d\d\.wav", Path(member).name):
                continue
            _, _, style, strength, text, repeat, actor = Path(member).stem.split("-")
            if style != "01":
                pairs["external", actor, text, style, repeat][strength == "02"] = audio(
                    archive.read(member)
                )
    return [(k, row[False], row[True]) for k, row in sorted(pairs.items()) if len(row) == 2]


def rank(differences, keys):
    train = np.array([key[0] == "train" for key in keys])
    delta = torch.as_tensor(np.asarray(differences), device="cuda", dtype=torch.float32)
    scale = delta[train].square().mean(0).sqrt().clamp_min(1e-5)
    x = delta[train] / scale
    w = torch.zeros(x.shape[1], device="cuda", requires_grad=True)
    opt = torch.optim.Adam([w], lr=0.03)
    for _ in range(250):
        opt.zero_grad()
        loss = softplus(-(x @ w)).mean() + 0.05 * w.square().sum()
        loss.backward()
        opt.step()
    weights = (w.detach() / scale).cpu().numpy()
    return weights, np.asarray(differences) @ weights


def report(scores, keys):
    for group in ("test", "external"):
        for method, s in scores.items():
            idx = [j for j, k in enumerate(keys) if k[0] == group]
            a = np.array([keys[j][1] for j in idx])
            outcomes = (s[idx] > 0) * 1.0 + 0.5 * (s[idx] == 0)
            actors = np.unique(a)
            rates = np.array([outcomes[a == t].mean() for t in actors])
            draws = np.random.default_rng(42).choice(rates, (10000, len(actors))).mean(axis=1)
            ci = np.percentile(draws, [2.5, 97.5])
            print(
                group,
                method,
                "actors",
                len(actors),
                "pairs",
                len(idx),
                "wins",
                outcomes.sum(),
                "accuracy",
                round(outcomes.mean(), 4),
                "actor mean",
                round(rates.mean(), 4),
                "actor bootstrap",
                ci.round(4),
            )


def embed(net, samples):
    # Limit padding by length. Wav2vec2-base has group norm and no attention mask in pretraining.
    groups = sorted(range(len(samples)), key=lambda j: len(samples[j]))
    vectors = [None] * len(samples)
    start = time.perf_counter()
    for pos in range(0, len(samples), 24):
        ids = groups[pos : pos + 24]
        seq = [torch.as_tensor(samples[j]) for j in ids]
        pad = torch.nn.utils.rnn.pad_sequence(
            [(x - x.mean()) / (x.var(unbiased=False) + 1e-7).sqrt() for x in seq], batch_first=True
        )
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            hidden = net(pad.cuda(), output_hidden_states=True).hidden_states[6].float()
            lengths = torch.tensor([(len(x) - 400) // 320 + 1 for x in seq], device="cuda")
            mask = (torch.arange(hidden.shape[1], device="cuda")[None, :] < lengths[:, None])[:, :, None]
            pooled = (hidden * mask).sum(1) / lengths[:, None]
            std = (((hidden - pooled[:, None]) ** 2 * mask).sum(1) / lengths[:, None]).sqrt()
            features = torch.cat((pooled, std), 1).cpu().numpy()
        for i, j in enumerate(ids):
            vectors[j] = features[i]
    print("Neural audio", len(samples), round(time.perf_counter() - start, 1), "seconds")
    return np.stack(vectors)


def separate(net, audio_rows, holdout):
    result = []
    for group in (False, True):
        indexes = [i for i, held in enumerate(holdout) if group == held]
        result.extend(zip(indexes, embed(net, [audio_rows[i] for i in indexes])))
    return np.stack([v for _, v in sorted(result)])


# Project the trained audio encoder's within-actor score onto the local measurements.
def public_speech():
    with tarfile.open("speech.tar.gz", "r:gz") as archive:
        for member in archive:
            m = re.fullmatch(r"(\d{4})_([A-Z]+)_([A-Z]+)_([A-Z]+)\.wav", Path(member.name).name)
            if not m or not member.isfile() or m[2] == "IEO":
                continue
            x = audio(archive.extractfile(member).read())
            if 16000 <= len(x) <= 16000 * 8:
                yield m[1], x


def single(speech):
    # Feed the exact desktop analyzer. Skip clipped or uncertain takes.
    program = """
const analysis = require('./prosody.js')(require('./yin.js'));
const data = require('node:fs').readFileSync(0);
let offset = 0;
const rows = [];
while (offset < data.length) {
  const count = data.readUInt32LE(offset);
  offset += 4;
  const clip = analysis.recording();
  clip.push(new Float32Array(data.buffer, data.byteOffset + offset, count));
  offset += 4 * count;
  const sample = clip.finish(0);
  if (!sample || sample.limited || !sample.hz || sample.span >= 16) {
    rows.push(null);
    continue;
  }
  const {point:p, detail:d} = sample;
  const v = [p[0],p[1],p[2],d.jitter,d.shimmer,d.balance,d.periodicity];
  rows.push(v.every(Number.isFinite) ? v : null);
}
console.log(JSON.stringify(rows));
"""
    rows = []
    for i in range(0, len(speech), 120):
        part = speech[i : i + 120]
        payload = b"".join(len(x).to_bytes(4, "little") + x.tobytes() for _, x in part)
        rows.extend(json.loads(subprocess.check_output(["node", "-e", program], input=payload)))
    return rows


def within(speech, single_x, teacher):
    actors = defaultdict(list)
    for (actor, _), x, y in zip(speech, single_x, teacher):
        if x is not None and np.isfinite(y):
            actors[actor].append([*x, y])
    xs = []
    for a, data in actors.items():
        if len(data) < 3:
            continue
        X = np.array(data)
        xs.extend([(int(a), row) for row in X - X.mean(0)])
    return np.array([a for a, _ in xs]), np.array([x for _, x in xs])


def distill(actor, xy):
    sub = xy[actor <= 1065]
    print(
        "training and held out clips",
        len(sub),
        len(xy) - len(sub),
        "actors",
        len(set(actor[actor <= 1065])),
        len(set(actor[actor > 1065])),
    )
    x = torch.tensor(sub[:, :-1], dtype=torch.float32, device="cuda")
    y = torch.tensor(sub[:, -1], dtype=torch.float32, device="cuda")
    sd = x.square().mean(0).sqrt()
    x = x / sd
    w = torch.linalg.solve(x.T @ x + 0.05 * len(x) * torch.eye(x.shape[1], device="cuda"), x.T @ y) / sd
    w = w.cpu().numpy()
    held = xy[actor > 1065]
    print(
        "student/pitch correlation with teacher on different speakers",
        np.corrcoef(held[:, :-1] @ w, held[:, -1])[0, 1],
        np.corrcoef(held[:, 0], held[:, -1])[0, 1],
    )
    print("relative weights", w.tolist())
    return w


def swaps(pairs):
    groups = defaultdict(dict)
    for k, l, h in pairs:
        if k[0] != "external":
            continue
        for strength, x in enumerate((l, h)):
            groups[k[1], k[2], k[3], strength][k[4]] = x
    return [(k, row["01"], row["02"]) for k, row in sorted(groups.items()) if len(row) == 2]


def paired_features(group):
    acoustics = single([(k, x) for k, l, h in group for x in (l, h)])
    selected = [
        (k, np.subtract(b, a)) for (k, _, _), a, b in zip(group, acoustics[::2], acoustics[1::2]) if a and b
    ]
    return [k for k, _ in selected], np.stack([d for _, d in selected])


def main():
    if not torch.cuda.is_available():
        raise RuntimeError("Run on a GPU with CUDA")
    for spec in inputs:
        fetch(*spec)
    print("Training on", torch.cuda.get_device_name())
    net, info = Wav2Vec2Model.from_pretrained(
        ".", local_files_only=True, weights_only=True, output_loading_info=True
    )
    if any("masked_spec_embed" not in name for name in info["missing_keys"]):
        raise ValueError("Incomplete audio encoder")
    net = net.eval().cuda()
    pairs = read_pairs()
    keys = [k for k, _, _ in pairs]
    print("Complete pairs", Counter(k[0] for k in keys))
    assert not {k[1] for k in keys if k[0] == "train"} & {k[1] for k in keys if k[0] == "test"}
    vectors = separate(
        net,
        [x for k, l, h in pairs for x in (l, h)],
        [k[0] != "train" for k, l, h in pairs for _ in range(2)],
    )
    head, scores = rank(vectors[1::2] - vectors[::2], keys)
    report({"encoder": scores}, keys)
    by_key = dict(zip(keys, scores))
    speech = list(public_speech())
    teacher = separate(net, [x for a, x in speech], [int(a) > 1065 for a, x in speech]) @ head
    actor, xy = within(speech, single(speech), teacher)
    student = distill(actor, xy)
    cutoff = np.median(np.abs(xy[actor <= 1065, :-1] @ student))
    print("Median absolute deviation from speaker mean on training clips", cutoff)
    deviations = []
    for speaker in sorted(set(actor[actor <= 1065])):
        pitch = xy[actor == speaker, 0]
        if len(pitch) >= 10:
            deviations.extend(abs(pitch - np.median(pitch)))
    floor = round(float(np.quantile(deviations, 0.9)), 1)
    print("Training pitch deviation, 90th percentile", floor, "semitones", len(deviations), "clips")
    external = [(k, l, h) for k, l, h in pairs if k[0] == "external"]
    ekeys, ex = paired_features(external)
    s = ex @ student
    print("Scorable test pairs", len(s))
    for name, value in [
        ("pitch", ex[:, 0]),
        ("compact", s),
        ("encoder", np.array([by_key[k] for k in ekeys])),
    ]:
        print(name, "wins, ties, losses", sum(value > 0), sum(value == 0), sum(value < 0))
    keep = (s * ex[:, 0] > 0) & (np.abs(ex[:, 0]) >= 2) & (abs(s) >= cutoff)
    print("Agreement plus margins, correct and attempted", sum(s[keep] > 0), sum(keep))
    print(
        "Pitch alone at equal coverage", sum(ex[np.abs(ex[:, 0]).argsort()[::-1][: int(sum(keep))], 0] > 0)
    )
    _, null_x = paired_features(swaps(pairs))
    for name, diff in [("different", ex), ("same instruction", null_x)]:
        pitch = diff[:, 0]
        large = (abs(pitch) >= floor) & (abs(pitch) < 10)
        corroborated = large & ((diff @ student) * np.sign(pitch) >= cutoff)
        for rule, mask in [("pitch", large), ("corroborated", corroborated)]:
            print(name, rule, "pairs, selected, higher", len(diff), sum(mask), sum(pitch[mask] > 0))
    y = null_x @ student
    compare = np.abs(null_x[:, 0]) >= 2
    print(
        "Same instructed level, large pitch shifts, concordant shifts",
        len(y),
        sum(compare),
        sum(compare & (y * null_x[:, 0] > 0) & (abs(y) >= cutoff)),
    )


if __name__ == "__main__":
    main()
