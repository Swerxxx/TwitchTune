# Offline Windows instrumental build

Use the Windows x64 CPython 3.14.10 embeddable ZIP, Windows CPython 3.14 wheels for both requirements files (including PySide6 Essentials/Addons), and Zig. The builder installs from the supplied local wheel directories with `--no-index`; missing dependencies fail the build.

```
python tools/build_portable_windows.py --embed /path/python-3.14.10-embed-amd64.zip --wheels /path/desktop-wheels --wheels /path/audio-wheels --zig /path/zig --model /path/UVR-MDX-NET-Inst_HQ_3.onnx --output /path/TwitchTune-Windows-x64.zip
```

The model must have SHA-256 `317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc`. `--model` can be omitted only if the verified model already exists at `assets/models/UVR-MDX-NET-Inst_HQ_3.onnx`. A missing or corrupt model fails the build. Its license/attribution notice is included alongside it. The model comes from UVR's public model repository; see the bundled notice for origin and MDX-Net credits.

Run the resulting TwitchTune.exe from the fully extracted archive. This portable entry point never installs instrumental dependencies or downloads its model; a damaged model yields a visible recovery instruction. Source and legacy PyInstaller runs retain their optional verified download behavior. The original pauses during preparation so its end cannot cancel a long CPU render. Successful completion resumes the chosen source from the saved position; cancellation/failure restores the original playing intent. Audio is decoded, separated on CPU and encoded on the local PC; no audio upload is used.

Offline integration command (requires Linux Qt and instrumental dependencies):

```
QT_QPA_PLATFORM=offscreen TWITCHTUNE_TEST_MODEL=/path/UVR-MDX-NET-Inst_HQ_3.onnx python -m unittest tests.test_instrumental
```

This clicks the actual GUI button and uses the existing worker with real ONNX and FFmpeg on synthetic stereo audio. It blocks model HTTP requests and checks completion, output and paused position restoration. Other tests cover cancellation, queued progress, missing portable model and timeout recovery after pausing during a load.

Before shipping, test the extracted archive on Windows x64 without system Python, including playback of both source and generated MP3, cancellation, track change and a second cached click. Linux tests cannot establish Windows DLL loading, audio hardware, Qt Windows plugin behavior or performance on a streamer PC.
