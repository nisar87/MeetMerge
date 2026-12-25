"""Spike 05: confirm the key packages import on Python 3.12 / Windows and print versions + key API names."""
import importlib.metadata as md, inspect, sys
print(sys.version)
for n in ["PySide6","pyaudiowpatch","soundfile","soxr","numpy","faster-whisper","ctranslate2","onnxruntime","sherpa-onnx","mcp","keyring","tomlkit","pycaw","av","uvicorn","starlette","pydantic","psutil","huggingface-hub"]:
    try: print(f"{n}=={md.version(n)}")
    except Exception as e: print(n, "MISSING", e)
from PySide6 import QtCore, QtWidgets, QtMultimedia
print("Qt", QtCore.qVersion(), "QtMultimedia ok:", hasattr(QtMultimedia, "QAudioSink"), hasattr(QtMultimedia,"QMediaPlayer"))
import ctranslate2
print("ct2 cuda devices:", ctranslate2.get_cuda_device_count())
try: print("ct2 cpu compute types:", ctranslate2.get_supported_compute_types("cpu"))
except Exception as e: print(e)
try: print("ct2 cuda compute types:", ctranslate2.get_supported_compute_types("cuda"))
except Exception as e: print("ct2 cuda:", type(e).__name__, str(e)[:200])
import sherpa_onnx
print("sherpa diar:", [n for n in dir(sherpa_onnx) if "iariz" in n or "SpeakerEmbedding" in n or "Clustering" in n])
import mcp, mcp.server
print("mcp.server names:", [n for n in dir(mcp.server) if not n.startswith("_")])
try:
    from mcp.server.fastmcp import FastMCP; print("fastmcp import OK")
except Exception as e: print("fastmcp import:", type(e).__name__, e)
from mcp.server.mcpserver import MCPServer
print("MCPServer.__init__", inspect.signature(MCPServer.__init__))
print("run", inspect.signature(MCPServer.run))
print("streamable_http_app", inspect.signature(MCPServer.streamable_http_app))
print("tool", inspect.signature(MCPServer.tool))
print("prompt", inspect.signature(MCPServer.prompt))
import keyring; print("keyring backend:", keyring.get_keyring())
import soundfile as sf; print("libsndfile:", sf.__libsndfile_version__, "FLAC" in sf.available_formats())
