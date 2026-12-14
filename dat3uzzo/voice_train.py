"""Train an optional personal delivery classifier from local, explicitly tagged measurements."""
from __future__ import annotations

import argparse
import json
from collections import Counter

from . import voice_store


def examples(db):
    rows = db.execute("""SELECT id, created, label, vector, json_extract(data, '$.measurements.source.microphone')
        FROM samples
        WHERE label IS NOT NULL AND vector IS NOT NULL ORDER BY created, id""").fetchall()
    # Do not let a previous input or an unassigned recording teach the current one.
    return [row for row in rows if row[4] == rows[-1][4] and row[4] != "unknown"]


def split(rows):
    sessions = []
    for row in rows:
        if not sessions or row[1] - sessions[-1][-1][1] >= 1800:
            sessions.append([])
        sessions[-1].append(row)
    labels = [label for label in voice_store.LABELS if any(r[2] == label for r in rows)]
    if "Neutral" not in labels or len(labels) < 2:
        raise ValueError("Label ordinary speech and at least one other delivery first.")
    # Keep whole recording sessions together so adjacent takes cannot straddle the split.
    for cut in range(len(sessions) - 1, 1, -1):
        train = [r for s in sessions[:cut] for r in s]
        test = [r for s in sessions[cut:] for r in s]
        counts, held = Counter(r[2] for r in train), Counter(r[2] for r in test)
        if all(counts[label] >= 6 and held[label] >= 2 and
               sum(any(r[2] == label for r in s) for s in sessions[:cut]) >= 2 for label in labels):
            return train, test, labels
    raise ValueError("Each label needs 6 examples across at least 2 sessions and 2 in later sessions. "
                     "A gap of 30 minutes separates sessions.")


def fit(rows, device):
    train, test, labels = split(rows)
    import torch

    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("This interpreter needs a CUDA-enabled torch installation and a compatible GPU.")
    torch.set_num_threads(1)

    def xy(group):
        x = torch.tensor([json.loads(r[3]) for r in group], dtype=torch.float32, device=device)
        y = torch.tensor([labels.index(r[2]) for r in group], dtype=torch.long, device=device)
        return x, y

    x, y = xy(train)
    check, truth = xy(test)
    mean = x.mean(0)
    scale = x.std(0).clamp_min(torch.tensor(
        [1, 1, 1, 3, 10, 0.3, 1, 2, 2, 0.5, 1, 3], device=device))
    x, check = (x - mean) / scale, (check - mean) / scale
    model = torch.nn.Linear(x.size(1), len(labels), device=device)
    torch.nn.init.zeros_(model.weight)
    torch.nn.init.zeros_(model.bias)
    weights = y.bincount().float().reciprocal()
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.03, weight_decay=0.1)
    for _ in range(150):
        optimizer.zero_grad()
        torch.nn.functional.cross_entropy(model(x), y, weight=weights).backward()
        optimizer.step()
    with torch.no_grad():
        prob, predicted = model(check).softmax(1).max(1)
        abstain = (prob < 0.8) | (check.abs().amax(1) > 4)
        predicted[abstain] = -1
        correct = predicted == truth
        baseline = (truth == y.bincount().argmax()).sum().item()
        false_cues = ((predicted > 0) & ~correct).sum().item()
        recall = [correct[truth == i].float().mean().item() for i in range(len(labels))]
        report = dict(train=len(train), held=len(test), correct=correct.sum().item(),
                      abstained=abstain.sum().item(), majority_correct=baseline,
                      false_cues=false_cues, recall=dict(zip(labels, recall)))
        if min(recall) < 0.75 or false_cues or report["correct"] <= baseline:
            return None, report
        return dict(mean=mean.tolist(), scale=scale.tolist(), labels=labels,
                    weights=model.weight.tolist(), bias=model.bias.tolist()), report


def train(device):
    with voice_store.archive() as db:
        rows = examples(db)
    model, report = fit(rows, device)
    if model:
        if rows[-1][4]:
            model["microphone"] = rows[-1][4]
        with voice_store.archive() as db:
            if examples(db) != rows:
                raise ValueError("Labels changed during training. Run training again.")
            db.execute("UPDATE preferences SET model=?", (json.dumps(model, allow_nan=False),))
    return dict(report, activated=bool(model), device=device)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    args = parser.parse_args()
    try:
        print(json.dumps(train(args.device), indent=2))
    except (ImportError, ValueError) as error:
        parser.exit(1, str(error) + "\n")
