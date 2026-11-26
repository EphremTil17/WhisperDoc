# Local speech engines

What it decides: the model, chunking and decoding settings of the self-hosted backend, for English dictation. Measured on 2026-11-26 on one RTX 3060 Ti (8 GB) under WSL2, through WhisperDoc's own engine code.

## Verdict

- **Keep Parakeet TDT 0.6B v2.** It has the best mean WER over five English test sets (6.48%) at about 50 ms per request. Parakeet v3, Phonon-2.5-English, Parakeet TDT 1.1B and Nemotron 3.5 ASR streaming 0.6B all score worse overall.
- **Transcribe long dictations while they are recorded** (`EngineStream`). For Parakeet, the transcript is identical and the median wait after key release falls from 0.80 s to 0.25 s for a 95-second dictation, measured end to end over the WebSocket. For Whisper, pause-cut windows with prompt chaining are also *more accurate* than one whole-file pass on long real speech.
- **Re-send a collapsed Parakeet window as two halves.** It recovers the rare window that comes back (nearly) empty: 5.15% → 2.08% on the 180 s set, and it never fired on real speech.
- **Whisper stays second to Parakeet** on every set. `int8_float16` is now its GPU default (1.1 GB less VRAM, WER within noise: 8.14% against 8.03% mean), beam 3 stays, and distil-large-v3.5 is a tie, not an upgrade.
- **Without a GPU, run Parakeet's 8-bit model on the CPU.** It keeps the GPU's accuracy, about half the LibriSpeech error rate published for Windows voice typing's cloud engine (a cross-benchmark comparison, see [on the CPU](#on-the-cpu)), at 1.7 s per 28 s of speech on an i7-14700K and 4.2 s on a 4-core laptop, about 3x faster than Whisper turbo.
- **Leaner images change nothing you can hear.** The Parakeet API image drops from 634 MB to 246 MB and the Whisper image from 5.23 GB to 2.57 GB, with the same transcripts. The sidecar moves to upstream parakeet.cpp v0.6.1, ~15% faster.

## Test sets

| Set | Clips | Audio | What it is |
|---|---:|---:|---|
| LibriSpeech test-clean / test-other | 2,620 / 2,939 | 5.4 h / 5.3 h | Read audiobooks, all clips |
| VoxPopuli | 1,000 | 2.7 h | Parliament speeches (spontaneous) |
| Earnings-22 | 1,000 | 2.0 h | Earnings calls: accents, numbers, names |
| AMI | 1,000 | 0.7 h | Meetings: short, conversational, fillers |
| Meanwhile | 64 | 1.0 h | Late-night monologues, ~1 min each (real long-form) |
| TED-LIUM long-form | 11 | 2.5 h | Whole talks (real long-form) |
| LibriSpeech long 45/90/180 s | 120 / 80 / 40 | 5.9 h | Consecutive utterances of one chapter joined with 0.35 s gaps (synthetic) |

The first five are the Open ASR Leaderboard's English sets (`hf-audio/esb-datasets-test-only-sorted`); capped sets are an evenly spaced subset, never the first N, since the set is sorted by length. WER is corpus WER after Whisper's English text normalizer. Whisper ran on 600 evenly spaced clips per set; every Whisper-against-Parakeet comparison below uses only the clips both ran.

## Model choice (production path, short clips)

WER, then median time per request (sidecar or engine, as the backend calls it).

| Model | LS clean | LS other | VoxPopuli | Earnings-22 | AMI | Mean |
|---|---:|---:|---:|---:|---:|---:|
| **Parakeet TDT 0.6B v2** (current) | 1.64% · 53 ms | 3.21% · 45 ms | 5.97% · 56 ms | 11.42% · 45 ms | **10.18%** · 27 ms | **6.48** |
| Phonon-2.5-English (v3 retrain) | 2.02% | 4.00% | 7.17% | **10.35%** | 11.03% | 6.91 |
| Parakeet TDT 0.6B v3 | 1.91% | 3.56% | 6.19% | 11.99% | 11.29% | 6.99 |
| Parakeet TDT 1.1B | **1.35%** · 65 ms | **2.61%** | **5.50%** | 14.62% | 15.40% | 7.90 |
| Nemotron 3.5 ASR streaming 0.6B, server (auto language) | 3.25% · 80 ms | 7.54% | 8.80% | 18.99% | 20.30% | 11.77 |
| Nemotron 3.5 ASR streaming 0.6B, CLI `--lang en` (100 clips/set) | 2.72% | 7.17% | 8.95% | 20.30% | 21.15% | 12.06 |

On the same clips as the Whisper runs (600 per set):

| Model | LS clean | LS other | VoxPopuli | Earnings-22 | AMI | Mean | Median latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| Parakeet v2 | **1.57%** | **3.19%** | **5.85%** | 10.91% | **10.21%** | **6.35** | ~50 ms |
| Whisper large-v3-turbo, beam 3 (current Whisper config) | 1.74% | 3.56% | 7.30% | 11.08% | 16.48% | 8.03 | ~260 ms |
| Whisper turbo, beam 1 | 1.77% | 3.70% | 8.66% | 11.16% | 16.87% | 8.43 | ~250 ms |
| Whisper turbo, `int8_float16` | 1.76% | 3.45% | 7.53% | 10.95% | 16.99% | 8.14 | ~245 ms |
| distil-large-v3.5 (CTranslate2) | 2.22% | 4.29% | 7.37% | **10.60%** | 15.68% | 8.03 | ~240 ms |

Notes:

- **v3's published English regression is real here**: worse than v2 on all five sets. Its multilingual support does not help an English-only user.
- **TDT 1.1B wins read speech and loses conversation.** On short AMI clips it invents words ("okay" and "exactly" become "thank you"), the failure dictation can least afford.
- **Nemotron's server mode is unusable for English**: `parakeet-server` has no language flag, auto-detection sometimes writes English speech in Devanagari (5 of 2,939 LibriSpeech-other clips, 8 in any non-Latin script), and even with `--lang en` it trails v2 by 2x on spontaneous speech. Its strength is cache-aware streaming (live partial text), which WhisperDoc does not show; see [streaming](#nemotron-streaming).
- **Whisper `int8_float16`** peaked at 3,067 MiB of GPU memory against 4,148 MiB for `float16`, about 7% faster, WER within noise.
- **Beam 1** saves only ~15 ms and costs VoxPopuli 1.4 points; beam 3 stays.

## Long dictations

WER · median engine time for the whole dictation · median time of the last request only (what is left after key release when windows are sent while recording).

| Parakeet v2 | 45 s (synthetic) | 90 s (synthetic) | 180 s (synthetic) | Meanwhile (real) | TED (real) |
|---|---:|---:|---:|---:|---:|
| 30 s windows (default) | 2.32% · 273 · 117 ms | 4.43% · 535 · 83 ms | 5.15% · 969 · 114 ms | 4.55% · 319 · 111 ms | 3.32% · 6.2 s · 99 ms |
| 60 s windows | 2.15% · 294 · 292 ms | 4.58% · 537 · 207 ms | 9.91% · 1058 · 85 ms | 4.40% · 322 · 283 ms | 3.21% · 5.7 s · 163 ms |
| Whole file | 2.15% · 263 ms | 1.90% · 602 ms | 3.77% · 1382 ms | 4.32% · 312 ms | 3.09% · 6.6 s |

- **On real speech, longer context buys 3-7% fewer errors** (Meanwhile 4.55% → 4.32%, TED 3.32% → 3.09%) but the whole dictation is then decoded after release: about 3x the wait on Meanwhile (312 against 111 ms) and 20x on 3-minute dictations (2.26 s against 0.11 s). A 13-minute talk in one piece peaked at 7.3 GB of GPU memory. GPU memory on this page is the whole GPU's nvidia-smi peak on a shared desktop card (about 4.3 GB of it idle desktop use), so compare figures with each other, not with a card's size. parakeet.cpp v0.6.1 now runs whole files without the out-of-memory failure that made chunking necessary in August (it switches to banded local attention above 8,192 encoder frames, ~11 minutes). Keeping 30 s windows and streaming them is the latency-first default; `PARAKEET_MAX_AUDIO_SECONDS` moves along this curve.
- **The synthetic long sets overstated the chunking cost.** Some 28-60 s windows of spliced audio came back empty or as a made-up sentence (one 28 s window returned "'Cause the menu is not a very important thing."), while both halves of the same window transcribed correctly, and dither did not change it. Real recordings never triggered it (zero lost runs of 15+ words across all Meanwhile and TED audio). The engine now re-sends a window of 15 s or more that returns under 0.5 words per second as two halves overlapping by 0.8 s, and keeps the halves when they hold more words. On v0.6.1 it fired 17 times, all on spliced audio (16 empty windows and one of 9 words; their halves held 35-85 words), never on Meanwhile or TED:

| Parakeet v2, v0.6.1 sidecar | 45 s | 90 s | 180 s | Meanwhile (real) | TED (real) |
|---|---:|---:|---:|---:|---:|
| 30 s windows, no guard | 2.32% | 4.43% | 5.15% | 4.55% | 3.32% |
| **30 s windows, halves guard (default)** | 2.32% | **2.14%** | **2.08%** | 4.55% | 3.32% |
| 300 s windows, guard (`PARAKEET_MAX_AUDIO_SECONDS=300`) | — | — | **1.79%** · 2.4 s | **4.32%** | **3.12%** |

Since this run the guard counts only voiced seconds (louder than the pause threshold), so a long window that is mostly a pause is not resent after release, and it splits at a pause or the quietest 0.1 s within 3 s of the middle rather than at the exact middle. Every window it fired on here was voiced throughout.

`PARAKEET_MAX_AUDIO_SECONDS=300` sends each dictation (at most 5 minutes) in one request: the most accurate setting (5–6% fewer errors on real speech), but the whole dictation is decoded after release. It ran inside the Compose sidecar's 3 GB memory limit (2.49 GiB peak), and the GPU's memory peaked ~3.3 GB above its idle level. It is for a GPU: on a 4-core laptop CPU a 5-minute dictation would take about 45 s, past the 30 s `PARAKEET_REQUEST_TIMEOUT_SECONDS`.

| Whisper turbo | 45 s | 90 s | 180 s | Meanwhile (real) | TED (real) |
|---|---:|---:|---:|---:|---:|
| Whole file (before) | 3.28% · 902 ms | 7.71% · 1876 ms | 5.47% · 3408 ms | 6.36% · 1007 ms | 3.50% · 17.3 s |
| **Pause-cut 28 s windows, prompt-chained** (now) | 3.03% · 336 ms left | 5.37% · 294 ms left | 2.63% · 320 ms left | **5.23%** · 352 ms left | **2.79%** · 292 ms left |
| Batched pipeline, batch 8 | 2.39% · 611 ms | 2.28% · 998 ms | 2.08% · 1623 ms | 5.41% · 651 ms | 3.07% · 8.0 s |

Pause-cut windows are both the most accurate on real long speech and the fastest after release, so `WhisperStream` uses them for WebSocket dictation. The "left" times are the last window's decode in the offline runner; over the real WebSocket (10 runs each, audio paced at 5x real time) the median wait after release was 262 ms for short clips, 485 ms for 90 s dictations and 644 ms on Meanwhile (p95 up to 905 ms). A window with no 0.3 s pause in its last 6 s (a noisy room, fast speech) now ends at its quietest 0.1 s instead of exactly at 28 s; the lab sets always had a pause there. For HTTP uploads, where the whole file arrives at once, the batched pipeline is about 2x faster than whole-file at near the same accuracy: a follow-up worth making.

## Nemotron streaming

Nemotron 3.5 ASR streaming 0.6B's distinguishing feature is cache-aware streaming: text appears while the user is still speaking. Through `parakeet-cli --stream --lang en`, on 50 clips per set (10 for 90 s):

| Same clips | LS clean | LS other | VoxPopuli | Earnings-22 | AMI | 90 s |
|---|---:|---:|---:|---:|---:|---:|
| Nemotron, cache-aware streaming (CPU) | 2.41% | 6.06% | 9.97% | 17.81% | 16.75% | 6.14% |
| Nemotron, offline `--lang en` | 2.23% | 5.76% | 10.37% | 17.25% | 19.85% | 5.71% |
| Parakeet v2 (production) | **1.30%** | **2.57%** | **8.36%** | **11.39%** | **12.63%** | **2.75%** |

Streaming costs Nemotron little against its own offline mode, but the model trails v2 on every set. Not integrated, for four reasons: lower English accuracy; in parakeet.cpp v0.6.1 its streaming mode prints no text on CUDA (CPU only); `parakeet-server` cannot set its language, so it sometimes answers in Devanagari; and it writes its language tag (`<en-US>`) into the text, which would be pasted (304 transcripts in the server runs). Worth revisiting only if the app wants live partial text while the user speaks; the backend's own streaming already makes the wait after release short.

## Release to text, end to end

The real product path: a client streams 200 ms PCM frames over `/ws` (paced at 5x real time), sends `end-of-stream`, and times the wait until the transcript arrives. Both API images are hardened like production and share the lab's lean build of the v0.6.1 sidecar, which gives the same text as the shipped upstream image (see the sidecar latency below).

| Dictation | before (v3.3.0) p50 / p95 | streaming p50 / p95 | Same transcript |
|---|---:|---:|---:|
| 8 s | 160 / 457 ms | 150 / 404 ms | 20/20 |
| 51 s | 523 / 627 ms | **352** / 530 ms | 20/20 |
| 95 s | 803 / 936 ms | **245** / 447 ms | 20/20 |
| 185 s | 1,388 / 1,535 ms | **371** / 651 ms | 20/20 |

Before, the wait grew with the dictation; with streaming it stays near one window's decode, 3.3x to 3.7x shorter for 90 s and longer, with every transcript identical. The API layer's own share of the old wait (release-to-text minus engine time) was 3.2 ms for short dictations and 26 ms for 185 s ones: a rewrite in a faster language could save at most that.

## Images

| Image | Before | After | How |
|---|---:|---:|---|
| Parakeet-mode API | 634 MB | **246 MB** | Audio-only static ffmpeg (3.4 MB instead of 135 MB), no `ffprobe`, non-root |
| parakeet.cpp sidecar, lean build | 4.52 GB | 1.24 GB | Lab only, not adopted: built for sm_86 (Ampere) only, so it cannot serve the RTX 20 floor. Distroless `cc-debian13`, non-root, only cudart + cuBLAS(Lt), NCCL off. The shipped sidecar is upstream v0.6.1 (4.52 GB) |
| Parakeet-mode API on Alpine | 634 MB | 332 MB | Measured, not adopted: musl Python imported the app in 1.17 s against 0.70 s, and the slim image is already smaller with the lean ffmpeg |
| Whisper API | 5.23 GB | **2.57 GB** | Audio-only ffmpeg, no cuDNN (1.1 GB), non-root |

**cuDNN is dead weight for Whisper.** A GPU transcription in `float16` or `int8_float16`, beam or batched, maps only CTranslate2 and cuBLAS/cuBLASLt (`/proc/self/maps`), and CTranslate2 4.9's library has no reference to cuDNN at all, so these transcription paths never load it. Without it, 2,992 of 3,000 transcripts were byte-identical and WER was unchanged on every set (the other 8 are run-to-run GPU variation). NVRTC stays: the RTX 3060 Ti never loaded it, but cuBLASLt opens `libnvrtc.so.12` to compile some kernels at run time, and NVIDIA ships it as a dependency of cuBLAS, so other GPUs may need it.

**Sidecar latency**, quiet GPU, Parakeet v2, 300 LibriSpeech clips and 80 dictations of 90 s:

| Sidecar image | Size | Short clip p50 / p95 | 90 s p50 | Transcripts |
|---|---:|---:|---:|---|
| August pin (before) | 4.5 GB | 58.4 / 140.5 ms | 680 ms | same WER |
| Upstream v0.6.1 | 4.52 GB | 49.9 / 131.4 ms | 600 ms | same WER |
| Lean v0.6.1 (lab only) | 1.24 GB | 50.5 / 113.7 ms | 542 ms | 300/300 identical to upstream |

Moving the sidecar from the August pin to v0.6.1 makes each request about 15% faster; the lean build gives the same text at a quarter of the size, but it targets one GPU generation, so it was not adopted.

The engine's `Connection: close` (one fresh connection per sidecar request) is still right on v0.6.1: reusing a keep-alive connection doubled the median request time (108 and 116 ms against 53 ms over two rounds of 300 clips).

## On the CPU

A CPU install only earns its place if it beats the dictation people already have: Windows voice typing (Win+H). Nobody publishes measurements of Win+H itself; it uses Microsoft's cloud speech service, whose real-time mode scores **3.4% on LibriSpeech clean and 6.7% on LibriSpeech other** and shows words about 0.5 s behind speech in [Picovoice's open benchmark](https://github.com/Picovoice/speech-to-text-benchmark) (2026-11), with the network on top. This is a cross-benchmark comparison, not like-for-like: Picovoice scores the full test sets with its own normalizer, while the rows below use 100-clip subsets (about 2,000 words, roughly ±0.7 points) with Whisper's normalizer. Treat a margin under a point as a tie.

Measured on two CPUs: an i7-14700K (20 cores, 28 threads) and an i5-8300H (a 2018 laptop chip, 4 cores, 8 threads, sharing the machine with other services). Accuracy is the same 100 clips per set for every row, int8 Whisper (beam 1 unless noted) and parakeet.cpp's CPU image:

| CPU engine | LS clean | LS other | VoxPopuli | Earnings-22 | AMI |
|---|---:|---:|---:|---:|---:|
| **Parakeet v2, 8-bit** (`q8_0`) | **1.43%** | **2.32%** | **6.88%** | 12.68% | **11.63%** |
| Whisper large-v3-turbo, beam 3 (the CPU default before) | 1.72% | 2.42% | 8.86% | **12.07%** | 17.87% |
| Whisper distil-large-v3.5 | 2.24% | 3.00% | 8.16% | 12.85% | 14.68% |
| Whisper small.en | 2.63% | 4.90% | 9.20% | 16.24% | 18.01% |
| Whisper distil-small.en | 3.63% | 7.59% | 9.32% | 14.96% | 15.51% |
| Whisper base.en | 3.82% | 7.59% | 9.36% | 20.75% | 18.98% |
| Whisper tiny.en | 5.64% | 13.18% | 10.77% | 22.02% | 25.48% |
| *Windows voice typing (cloud engine, Picovoice)* | *3.4%* | *6.7%* | | | |

Speed is the median time to decode one 28-second window of real speech (the longest piece a dictation waits for after key release), at the best thread count, with peak memory:

| CPU engine | i7-14700K | i5-8300H | Memory |
|---|---:|---:|---:|
| **Parakeet v2, 8-bit** | **1.66 s** | **4.18 s** | 1.2 GB |
| Parakeet v2, f16 | 1.64 s | 4.04 s | 1.6 GB |
| Whisper large-v3-turbo, beam 3 | 4.74 s | 13.18 s | 2.1–2.6 GB |
| Whisper distil-large-v3.5 | 3.63 s | 10.72 s | 1.9 GB |
| Whisper small.en | 1.76 s | 3.55 s | 1.3 GB |
| Whisper distil-small.en | 1.09 s | 3.03 s | 0.6 GB |
| Whisper base.en | 0.70 s | 1.48 s | 0.4 GB |
| Whisper tiny.en | 0.47 s | 1.17 s | 0.3 GB |

- **Parakeet 8-bit is the CPU engine.** It is as accurate on the CPU as Parakeet on a GPU, and as the f16 model on the CPU (the same clips scored the same within 0.1 point), about half the Windows engine's error rate, and about 3x faster than Whisper turbo in half the memory. The 8-bit model is no slower than f16 on a CPU and needs 70% of the memory. A new `./setup.sh` install on the CPU defaults to it.
- **For Whisper on the CPU, small.en is the choice:** the smallest model in the range of the Windows engine on both LibriSpeech sets (2.63% and 4.90% against 3.4% and 6.7%), at 3.6 s per 28 s window on the laptop. `./setup.sh` sets it with beam 1 when an install moves to the CPU, unless you chose another model. The smaller models are faster but lose to Windows on accuracy; base.en with beam 3 also falls into repetition loops on meetings (33% on AMI).
- **More threads are slower.** Every model was fastest at 4 to 8 threads: on the 14700K, turbo took 4.7 s at 8 threads, 8.4 s at 16 and 13.1 s at 28 (its efficiency cores and hyper-threads hold the others back), and on the 4-core laptop 4 threads beat 8. The defaults stay at 4 (CTranslate2's own default for Whisper, `PARAKEET_THREADS=4` for Parakeet).
- **What a dictation waits for.** Windows are decoded while the user is still speaking, so after key release only the last one is left: a 10-second dictation, or the last 10 seconds of a long one, takes about a third of the times above.
- **The 30-second window stays on the CPU.** Shorter windows would shorten the last decode, but each extra cut costs accuracy on real long speech: on Meanwhile, Parakeet 8-bit on the CPU made 5.56% errors with 10 s windows and 4.94% with 15 s, against 4.60% with 30 s (2.88%, 2.57% and 2.28% on 90 s dictations).

## Below the supported GPU floor

The GPU floor is Turing (RTX 20 series, compute capability 7.5) with NVIDIA driver 580 or newer, because parakeet.cpp's image is CUDA 13. A fresh install on a GTX 1060 3 GB (Pascal, compute capability 6.1, driver 550) showed what lies below it: the Parakeet image cannot start, and CTranslate2 refuses Whisper's `float16` and `int8_float16`. `setup.sh` now refuses such a GPU and runs on the CPU, where `large-v3-turbo` with beam 3 took 26.9 s for an 11 s clip on 8 shared cores (about 2.4x real time), so a smaller `MODEL_NAME` is the CPU choice.

## Running it again

The harness behind this page (test-set preparation, runners through the backend's own engines, the WebSocket release-to-text client, scorer and tables) is kept outside the repository; only its results are published here. Ask for it if you want to rerun these numbers.
