# How to read a voice cue

Imagine someone says “check the second draft” twice. The words match. In one recording, pitch and level rise together on “second”. That is a reason to double-check which draft they meant. It gives no authority to edit the draft. If the audio cannot be matched to a specific word in the transcript, the analyzer leaves out the emphasis cue.

## What the numbers mean

| Cue | Measurement | How to use it |
|---|---|---|
| Source | Recording client and, when available, a local microphone alias. The stock phone client leaves the microphone unknown. | Equipment, processing, distance and speaking habits can change together. Acoustics alone cannot identify the hardware. |
| Take | One recording, with its own estimated local start time and a range in a mixed message. Mobile start time uses upload arrival minus audio length. | Apply cues only to that section. The time of sending can differ from the recording time. |
| Median pitch, Hz | Middle fundamental frequency of confident voiced frames. [YIN](https://pubmed.ncbi.nlm.nih.gov/12002874/) estimates periodicity. | Compare the same speaker and recording setup. Octave errors, creaky voice and background voices can distort the estimate. |
| Pitch span, st | Distance from the 10th to 90th percentile. A semitone difference is `12 × log2(higher Hz / lower Hz)` for a rise. Signed differences use current over reference. | A lower register can have the same span. A wide span describes melodic variation. |
| Recent | Up to 32 earlier usable clips. The pitch difference appears even when small. “Than usual” requires at least six observations and a change of at least 2.5 median absolute deviations, with a floor of 2 st for pitch, 2.5 st for span or 25 wpm for pace. | A normal fluctuation should rarely change a response. These are engineering thresholds. |
| Pitch and pace ranks | After 12 earlier usable takes, count the percentage below this value, giving ties half credit. | A pace rank of 90% places the take near the fast end of this input's recent history. It says nothing about a deadline. |
| Possibly stronger or softer delivery | A large pitch change and a learned score agree on direction. | Check for an explicit correction or a contrast in the wording. A question remains a question. Intensity alone gives no authority to act. |
| Pitch tracking uncertain | Missing pitch or a span of at least 16 semitones. | The analyzer withholds pitch, word stress and finish cues. Pace and pauses may still be useful. |
| Similar time | Prior recordings within two hours of the same local clock time, including across midnight. | A large recent difference and a small same-time difference can coexist. The latter suggests a familiar pattern for this hour. |
| Similar gaps | Time from the end of the last usable clip to the start of this one. Groups are under 5, 5 to under 30, 30 to under 180, and 180 or more minutes. | A gap measures use of this recorder. It cannot say whether someone was speaking elsewhere, awake or working. |
| First to last quarter | Difference of median pitch in the outer quarters of the spoken span. Requires 12 seconds and enough confident frames in both quarters. | Describes a change during the recording. The last phrase alone can differ from this trend. |
| Rising or falling finish | Compares the beginning and end of a short voiced window within the final phrase. | Check the wording for a question. Intonation patterns depend on language and dialect. |
| Pace and quiet share | Transcript words per minute from first to last detected speech within a take. The quiet percentage counts internal pauses of at least 0.4 seconds. | The display divides total spoken words by total spoken minutes. It excludes pastes and gaps between recordings. Transcription and filler removal affect word count. |
| Rhythm | Spacing of voiced energy peaks. Density is peaks per second after subtracting detected gaps. | A local acceleration can occur even at ordinary overall pace. Peaks do not correspond one-to-one with syllables. |
| Possible emphasis | A sustained local increase of at least 5 dB and 2 to under 10 st above nearby speech. The cue names the likely word and quotes the matching phrase. | Check the phrase against the sentence, especially negation. [Prominence research](https://pubmed.ncbi.nlm.nih.gov/39556371/) supports examining several cues. Duration and language also matter. The study did not validate these cutoffs or the word match. |
| Level range and quality flags | Upper voiced level relative to median, in dB. Loss of bandwidth, a step in level or sustained drift can suppress comparisons. | With uncertain quality, rely on the text. An obstruction, moving away, compression, automatic gain, a different microphone or changes of vowel can look similar. |
| Oscillation | A regular 4 to 8 Hz fluctuation over a continuous voiced second after removing slope. | Describes periodic modulation. A recording alone does not establish a tremor or distress. |
| Jitter and shimmer | Approximate differences in successive cycle duration and amplitude, in percent. | [Praat on jitter](https://www.fon.hum.uva.nl/praat/manual/Voice_2__Jitter.html) and [shimmer](https://www.fon.hum.uva.nl/praat/manual/Voice_3__Shimmer.html) describes sustained vowels. Treat connected speech as exploratory. [Microphone placement](https://pubmed.ncbi.nlm.nih.gov/8114484/) affects these measures. |
| Harmonic balance and periodicity | First versus second harmonic power in dB and median periodicity score. The latter is not a probability of correctness. | Joint shifts can sound breathier or more pressed. Vowels, room acoustics and filtering can produce similar changes. |
| Resemblance to tagged examples | Optional similarity to the user's own labeled deliveries. Default operation needs no tags. | A tentative resemblance cannot establish frustration, excitement or sarcasm. [This Cantonese study](https://pubmed.ncbi.nlm.nih.gov/40413603/) illustrates speaker variability. Transfer to other languages needs testing. |

Both time comparisons require at least six observations across at least three earlier local dates in the last 28 days. Each date contributes one median, so a busy evening cannot dominate the result. A changed UTC offset excludes a day from these comparisons. Older samples without timestamps can contribute to the recent comparison only. Separate recordings by speaker and device. The engine cannot recognize a speaker or distinguish a different person using the same profile.

## Why avoid guessing the cause?

[A morning and evening study](https://pubmed.ncbi.nlm.nih.gov/10622518/) found no clear time effect on voice range profiles in its small, specific population. [A study of morning voice](https://pubmed.ncbi.nlm.nih.gov/30527970/) found its main difference in harmonic noise measures in women. [Controlled sleep deprivation](https://pubmed.ncbi.nlm.nih.gov/38315733/) affected individuals differently. [A vocal loading experiment](https://pubmed.ncbi.nlm.nih.gov/39721879/) examined strenuous voice use and recovery. None gives a dependable rule for translating a low pitch after a gap into sleepiness, recent waking or lack of speech.

Acoustic feature extraction has a long history. [GeMAPS and eGeMAPS](https://audeering.github.io/opensmile-python/) are useful comparisons. This implementation uses a small streaming estimator that can run in a browser. Its emphasis, quality and time rules have no measured field error rate. A fixed pitch cutoff would mistake individual differences for changes of delivery.

## What the public speech experiment tested

The task was to rank two performances of the same words by the same actor, keeping the portrayed emotion fixed. Training used [CREMA-D](https://doi.org/10.1109/TAFFC.2014.2336244) by Cao and colleagues, under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/). The external research check used speech from [RAVDESS](https://doi.org/10.5281/zenodo.1188976) by Livingstone and Russo, [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). No external test audio trained the model. The experiment uses no personal recordings.

On a GPU, a linear ranker learned from 325 pairs using a frozen [wav2vec 2.0 encoder](https://huggingface.co/facebook/wav2vec2-base). Separate batches kept evaluation audio out of the training padding. The ranker chose the instructed stronger delivery in 121 of 130 pairs from other actors and 513 of 672 pairs in the external corpus. A smaller regression learned to approximate its within-speaker scores from 1,296 other utterances by training speakers. It uses pitch, pitch span, level range, jitter, shimmer, harmonic balance and periodicity.

On 466 external pairs with usable features, pitch alone won 407 comparisons with 5 ties. The compact model won 393 and the encoder won 367. Running the encoder during dictation would cost more without improving those results.

The compact model can suppress a tentative interpretation. The pitch difference must reach 6.1 semitones (the 90th percentile of absolute deviations from training speakers' medians) and stay below 10. The score must move in the same direction by at least 0.822312, the median absolute departure from the training speakers' mean scores. On those pairs this selected 102, with 101 directions correct. In 499 repeat pairs at the same instructed intensity, pitch alone flagged 19 and the extra check reduced that to 17. Repeats can still sound different. These exploratory choices used the benchmark and need independent validation.

Live comparisons require 12 usable earlier takes with complete features and a shift of at least 2.5 median absolute deviations on that input. This compares different messages against recent medians. The experiment did not test that task, personal accuracy or emotional state. The local calculation runs once per take without loading the encoder. There is no cloud connection for scoring.

To reproduce the research check, copy `eval/delivery_rank.py`, `web/lib/yin.js` and `web/lib/prosody.js` into an empty disposable GPU workspace. Use Python 3.13, Node 22, CUDA PyTorch, Transformers, NumPy, SciPy, SoundFile and Requests. Run `python delivery_rank.py` there. It downloads checksum-verified public inputs into that folder. Discard the workspace after use.

## Check a claim on your own voice

Run `python -m dat3uzzo.voice_compare` for a local summary of recent source-labelled measurements. It reads voice records from up to 5,000 recent user messages. It skips uncertain, short and unassigned samples. An unknown phone microphone groups recordings by client category, which can include different headsets.

The report tests how well the median of 6, 16 or 32 prior takes from the same source predicts pitch. It also checks the last 32 takes across sources. All four estimates use the same later takes, with the entire current message left out. It reports mean absolute error in Hz after at least six eligible predictions with mixed input history. Smaller errors show which reference worked better for those recordings. They cannot establish why the recordings differed.

Repeat a short sentence with the same microphone, then vary distance, the stressed word or the length of one pause independently. Compare the output before and after each change. For personalization, predict each later recording using only earlier dates. Compare absolute pitch errors against the recent median on the same eligible clips, and count abstentions. Report how often the time comparison improves the error. Keep timing as descriptive context until it helps on later days.

To check the synthetic examples, run `node --test tests/prosody.test.cjs`.
