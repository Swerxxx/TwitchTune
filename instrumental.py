"""Generate and cache an instrumental mix locally using the UVR MDX-Net model."""
from contextlib import contextmanager, ExitStack, suppress
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import os
import re
import subprocess
import sys

import imageio_ffmpeg
import numpy as np
import onnxruntime
import requests

MODEL_NAME = 'UVR-MDX-NET-Inst_HQ_3.onnx'
MODEL_URL = 'https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/' + MODEL_NAME
MODEL_SHA256 = '317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc'
MODEL_SIZE = 66_759_214
SAMPLE_RATE = 44_100
FFT_SIZE = 6144
HOP = 1024
FREQUENCIES = 3072
FRAMES = 256
CHUNK = HOP * (FRAMES - 1)
OVERLAP = 12 * HOP
STEP = CHUNK - OVERLAP


def check_cancelled(cancelled):
    if cancelled():
        raise ValueError('Подготовка инструментала отменена.')


def model_file(folder, cancelled):
    # The release owns its read-only model; never copy 67 MB into the profile.
    bundled = Path(__file__).resolve().parent / 'assets' / 'models' / MODEL_NAME
    portable = getattr(sys, '_twitchtune_portable', False)
    target = bundled if portable or bundled.is_file() else Path(folder) / MODEL_NAME
    if target.is_file() and target.stat().st_size == MODEL_SIZE:
        with target.open('rb') as current:
            if file_digest(current, 'sha256').hexdigest() == MODEL_SHA256:
                return target
    check_cancelled(cancelled)
    if portable:
        raise ValueError('Модель инструментала отсутствует или повреждена. Распакуй полный архив TwitchTune заново; интернет для кнопки «Бит» не требуется.')
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix='.part', delete=False) as output:
            temporary = Path(output.name)
            digest = sha256()
            with requests.get(MODEL_URL, stream=True, timeout=(8, 8)) as response:
                response.raise_for_status()
                for block in response.iter_content(256 * 1024):
                    check_cancelled(cancelled)
                    if output.tell() + len(block) > MODEL_SIZE:
                        raise ValueError('Получен неверный размер модели инструментала.')
                    output.write(block)
                    digest.update(block)
            if output.tell() != MODEL_SIZE or digest.hexdigest() != MODEL_SHA256:
                raise ValueError('Проверка модели инструментала не прошла. Попробуй ещё раз.')
        check_cancelled(cancelled)
        temporary.replace(target)
        return target
    except requests.RequestException:
        raise ValueError('Не удалось скачать модель инструментала с GitHub. Проверь соединение и повтори.') from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class InstrumentalModel:
    def __init__(self, path):
        settings = onnxruntime.SessionOptions()
        settings.intra_op_num_threads = min(3, os.cpu_count() or 1)
        settings.inter_op_num_threads = 1
        self.session = onnxruntime.InferenceSession(str(path), sess_options=settings, providers=['CPUExecutionProvider'])
        self.window = (.5 - .5 * np.cos(2 * np.pi * np.arange(FFT_SIZE) / FFT_SIZE)).astype(np.float32)
        self.weights = np.zeros(CHUNK + FFT_SIZE, dtype=np.float32)
        for start in range(0, CHUNK + 1, HOP):
            self.weights[start:start + FFT_SIZE] += self.window ** 2

    def predict(self, samples):
        centered = np.pad(samples.T, ((0, 0), (FFT_SIZE // 2, FFT_SIZE // 2)), mode='reflect')
        frames = np.lib.stride_tricks.sliding_window_view(centered, FFT_SIZE, axis=-1)[:, ::HOP]
        spectra = np.fft.rfft(frames * self.window)[..., :FREQUENCIES].transpose(0, 2, 1)
        # MDX-Net expects real/imaginary planes for each stereo channel.
        model_input = np.stack((spectra.real, spectra.imag), axis=1).reshape(1, 4, FREQUENCIES, FRAMES)
        model_input = np.ascontiguousarray(model_input, dtype=np.float32)
        model_input[:, :, :3] = 0
        estimate = self.session.run(['output'], {'input': model_input})[0][0]
        spectrum = estimate[::2] + 1j * estimate[1::2]
        frames = np.fft.irfft(spectrum.transpose(0, 2, 1), n=FFT_SIZE)
        wave = np.zeros((2, CHUNK + FFT_SIZE), dtype=np.float32)
        for index, frame in enumerate(frames.transpose(1, 0, 2)):
            start = index * HOP
            wave[:, start:start + FFT_SIZE] += frame * self.window
        center = slice(FFT_SIZE // 2, -FFT_SIZE // 2)
        return (1.022 * wave[:, center] / self.weights[center]).T


@contextmanager
def audio_process(arguments, **pipes):
    process = subprocess.Popen(arguments, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), **pipes)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        for pipe in (process.stdin, process.stdout):
            if pipe and not pipe.closed:
                pipe.close()
        process.wait()


def render(source, destination, model, cancelled, progress=lambda message: None):
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    command = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin']
    pcm = ['-f', 'f32le', '-ar', str(SAMPLE_RATE), '-ac', '2']
    decode = command + ['-protocol_whitelist', 'file', '-i', str(source), '-map', '0:a:0'] + pcm + ['pipe:1']
    encode = command + pcm + ['-i', 'pipe:0', '-c:a', 'libmp3lame', '-q:a', '2', '-f', 'mp3', '-y', str(destination)]
    ramp = np.linspace(0, 1, OVERLAP, dtype=np.float32)[:, None]
    chunk = np.zeros((CHUNK, 2), dtype=np.float32)
    previous = None
    processed = False
    elapsed = 0
    with ExitStack() as processes:
        decoder = processes.enter_context(audio_process(decode, stdout=subprocess.PIPE))
        encoder = processes.enter_context(audio_process(encode, stdin=subprocess.PIPE))

        def write(samples):
            encoder.stdin.write(np.clip(samples, -1, 1).astype('<f4').tobytes())

        while True:
            check_cancelled(cancelled)
            block = decoder.stdout.read(STEP * 8)
            if not block:
                if previous is not None:
                    write(previous)
                break
            processed = True
            samples = np.frombuffer(block, dtype='<f4').reshape(-1, 2)
            count = len(samples)
            elapsed += count
            progress(f'Обработка: {elapsed / SAMPLE_RATE:.0f} с аудио · отменить')
            chunk[OVERLAP:OVERLAP + count] = samples
            chunk[OVERLAP + count:] = 0
            estimate = model.predict(chunk)
            check_cancelled(cancelled)
            if previous is not None:
                write(previous * (1 - ramp) + estimate[:OVERLAP] * ramp)
            if count < STEP:
                write(estimate[OVERLAP:OVERLAP + count])
                break
            write(estimate[OVERLAP:STEP])
            previous = estimate[STEP:]
            chunk[:OVERLAP] = chunk[STEP:]
        encoder.stdin.close()
        if decoder.wait(timeout=10) or encoder.wait(timeout=10):
            raise ValueError('FFmpeg не смог обработать аудио. Проверь, что исходный трек воспроизводится.')
    if not processed or destination.stat().st_size == 0:
        raise ValueError('Исходный файл не содержит доступного аудио.')


def instrumental_file(source, ident, model_folder, cancelled, progress=lambda message: None):
    if not re.fullmatch(r'[a-f0-9]{32}', ident):
        raise ValueError('Не удалось определить текущую заявку.')
    source = Path(source).resolve(strict=True)
    info = source.stat()
    key = sha256(repr((source.name, info.st_size, info.st_mtime_ns, MODEL_SHA256)).encode()).hexdigest()[:20]
    folder = source.parent / (ident + '.stems')
    target = folder / (key + '.mp3')
    if target.is_file() and target.stat().st_size > 0:
        return target
    progress('Проверка модели… · отменить')
    model_path = model_file(model_folder, cancelled)
    progress('Загрузка модели… · отменить')
    try:
        model = InstrumentalModel(model_path)
    except Exception as exc:
        raise ValueError('Не удалось загрузить ONNX-модель. Распакуй полный Windows-архив заново. Подробности: ' + str(exc)) from exc
    check_cancelled(cancelled)
    folder.mkdir(exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=folder, suffix='.part', delete=False) as output:
            temporary = Path(output.name)
        render(source, temporary, model, cancelled, progress)
        check_cancelled(cancelled)
        current = source.stat()
        if (current.st_size, current.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
            raise ValueError('Файл трека изменился во время подготовки инструментала.')
        temporary.replace(target)
        return target
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        check_cancelled(cancelled)
        raise ValueError('Обработка инструментала не удалась. Проверь FFmpeg, доступ к файлу и свободное место. Подробности: ' + str(exc)) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        with suppress(OSError):
            folder.rmdir()
