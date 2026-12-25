"""Spike 07: sanity check of the transcription stack on CPU (no GPU, no ffmpeg).
 - builds a ~75 s two-voice clip from Windows TTS lines in .tmp/speech (repeated 3x with pauses)
 - faster-whisper (model from argv[1], default tiny), int8, CPU, word timestamps, audio passed as numpy array
 - sherpa-onnx offline diarization (pyannote-segmentation-3.0 + a speaker embedding model), no token
Run: uv run python spikes/07_whisper_diarize.py [tiny|small|...]
"""
import sys, time, os
import numpy as np, soundfile as sf
HOME = ".tmp"
os.environ.setdefault("HF_HOME", os.path.abspath(".tmp/models/hf"))
parts = []
for rep in range(3):
    for i in range(4):
        a, sr = sf.read(f"{HOME}/speech/line{i}.wav", dtype="float32"); assert sr == 16000
        parts += [a, np.zeros(int(0.8 * sr), dtype=np.float32)]
audio = np.concatenate(parts); dur = len(audio) / 16000
sf.write(f"{HOME}/speech/clip.flac", audio, 16000, format="FLAC")
print(f"clip: {dur:.1f} s")

from faster_whisper import WhisperModel
name = sys.argv[1] if len(sys.argv) > 1 else "tiny"
t = time.perf_counter(); model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=4)
print(f"load {name}: {time.perf_counter()-t:.1f} s")
t = time.perf_counter()
segs, info = model.transcribe(audio, beam_size=5, word_timestamps=True, vad_filter=True)
segs = list(segs); el = time.perf_counter() - t
print(f"transcribe {name} int8 cpu 4 threads: {el:.1f} s for {dur:.1f} s audio -> RTF {el/dur:.3f}; language={info.language} p={info.language_probability:.2f}")
for s in segs[:4]:
    print(f"  [{s.start:6.2f}-{s.end:6.2f}] {s.text.strip()}  (words: {len(s.words)}, first: {s.words[0].word!r}@{s.words[0].start:.2f})")

import sherpa_onnx
for emb in ("titanet_small.onnx", "campplus_en.onnx"):
    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=f"{HOME}/models/sherpa-onnx-pyannote-segmentation-3-0/model.onnx"), num_threads=4),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=f"{HOME}/models/{emb}", num_threads=4),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=0.5),
        min_duration_on=0.3, min_duration_off=0.5)
    assert cfg.validate()
    sd = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    t = time.perf_counter(); res = sd.process(audio).sort_by_start_time(); el = time.perf_counter() - t
    spk = sorted({r.speaker for r in res})
    print(f"diarize [{emb}] {el:.1f} s -> RTF {el/dur:.3f}; speakers found: {len(spk)}; segments: {len(res)}")
    print("   ", " ".join(f"{r.start:.1f}-{r.end:.1f}:S{r.speaker}" for r in res[:8]))
