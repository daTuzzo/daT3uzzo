# How to read a voice cue

Imagine someone says “check the second draft” twice. The words match. In one recording, pitch and level rise together on “second”. That is a reason to double-check which draft they meant. It gives no authority to edit the draft. If the word alignment fails, the listener gets the time of the peak and should leave the word unspecified.

## What the numbers mean

| Cue | Measurement | How to use it |
|---|---|---|
| Median pitch, Hz | Middle fundamental frequency of confident voiced frames. [YIN](https://pubmed.ncbi.nlm.nih.gov/12002874/) estimates periodicity. | Compare the same speaker and recording setup. Octave errors, creaky voice and background voices can distort the estimate. |
| Pitch span, st | Distance from the 10th to 90th percentile. A semitone difference is `12 × log2(higher Hz / lower Hz)` for a rise. Signed differences use current over reference. | A lower register can have the same span. A wide span describes melodic variation. |
| Recent | Up to 32 earlier usable clips. The pitch difference appears even when small. “Than usual” requires at least six observations and a change of at least 2.5 median absolute deviations, with a floor of 2 st for pitch, 2.5 st for span or 25 wpm for pace. | A normal fluctuation should rarely change a response. These are engineering thresholds. |
| Similar time | Prior recordings within two hours of the same local clock time, including across midnight. | A large recent difference and a small same-time difference can coexist. The latter suggests a familiar pattern for this hour. |
| Similar gaps | Time from the end of the last usable clip to the start of this one. Groups are under 5, 5 to under 30, 30 to under 180, and 180 or more minutes. | A gap measures use of this recorder. It cannot say whether someone was speaking elsewhere, awake or working. |
| First to last quarter | Difference of median pitch in the outer quarters of the spoken span. Requires 12 seconds and enough confident frames in both quarters. | Describes a change during the recording. The last phrase alone can differ from this trend. |
| Rising or falling finish | Compares the beginning and end of a short voiced window within the final phrase. | Check the wording for a question. Intonation patterns depend on language and dialect. |
| Pace and quiet share | Transcript words per minute of spoken span, including internal quiet intervals of at least 0.4 seconds. The percentage counts those gaps. | Transcription, translation, language and filler removal affect word count. A pause can mark a boundary, a breath or an interruption. |
| Rhythm | Spacing of voiced energy peaks. Density is peaks per second after subtracting detected gaps. | A local acceleration can occur even at ordinary overall pace. Peaks do not correspond one-to-one with syllables. |
| Possible emphasis | A sustained local increase of at least 5 dB and 2 to under 10 st above nearby speech. Times start at first detected speech. | [Prominence research](https://pubmed.ncbi.nlm.nih.gov/39556371/) supports examining several cues. Duration and language also matter. The study did not validate these cutoffs. |
| Level range and quality flags | Upper voiced level relative to median, in dB. Loss of bandwidth, a step in level or sustained drift can suppress comparisons. | With uncertain quality, rely on the text. An obstruction, moving away, compression, automatic gain, a different microphone or changes of vowel can look similar. |
| Oscillation | A regular 4 to 8 Hz fluctuation over a continuous voiced second after removing slope. | Describes periodic modulation. A recording alone does not establish a tremor or distress. |
| Jitter and shimmer | Approximate differences in successive cycle duration and amplitude, in percent. | [Praat on jitter](https://www.fon.hum.uva.nl/praat/manual/Voice_2__Jitter.html) and [shimmer](https://www.fon.hum.uva.nl/praat/manual/Voice_3__Shimmer.html) describes sustained vowels. Treat connected speech as exploratory. [Microphone placement](https://pubmed.ncbi.nlm.nih.gov/8114484/) affects these measures. |
| Harmonic balance and periodicity | First versus second harmonic power in dB and median periodicity score. The latter is not a probability of correctness. | Joint shifts can sound breathier or more pressed. Vowels, room acoustics and filtering can produce similar changes. |
| Resemblance to tagged examples | Optional similarity to the user's own labeled deliveries. Default operation needs no tags. | A tentative resemblance cannot establish frustration, excitement or sarcasm. [This Cantonese study](https://pubmed.ncbi.nlm.nih.gov/40413603/) illustrates speaker variability. Transfer to other languages needs testing. |

Both time comparisons require at least six observations across at least three earlier local dates in the last 28 days. Each date contributes one median, so a busy evening cannot dominate the result. A changed UTC offset excludes a day from these comparisons. Older samples without timestamps can contribute to the recent comparison only. Separate recordings by speaker and device. The engine cannot recognize a speaker or distinguish a different person using the same profile.

## Why avoid guessing the cause?

[A morning and evening study](https://pubmed.ncbi.nlm.nih.gov/10622518/) found no clear time effect on voice range profiles in its small, specific population. [A study of morning voice](https://pubmed.ncbi.nlm.nih.gov/30527970/) found its main difference in harmonic noise measures in women. [Controlled sleep deprivation](https://pubmed.ncbi.nlm.nih.gov/38315733/) affected individuals differently. [A vocal loading experiment](https://pubmed.ncbi.nlm.nih.gov/39721879/) examined strenuous voice use and recovery. None gives a dependable rule for translating a low pitch after a gap into sleepiness, recent waking or lack of speech.

Acoustic feature extraction has a long history. [GeMAPS and eGeMAPS](https://audeering.github.io/opensmile-python/) are useful comparisons. This implementation uses a small streaming estimator that can run in a browser. Its emphasis, quality and time rules have no measured field error rate. A fixed pitch cutoff would mistake individual differences for changes of delivery.

## Check a claim on your own voice

Repeat a short sentence with the same microphone, then vary distance, the stressed word or the length of one pause independently. Compare the output before and after each change. For personalization, predict each later recording using only earlier dates. Compare absolute pitch errors against the recent median on the same eligible clips, and count abstentions. Report how often the time comparison improves the error. Keep timing as descriptive context until it helps on later days.

To check the synthetic examples, run `node --test tests/prosody.test.cjs`.
