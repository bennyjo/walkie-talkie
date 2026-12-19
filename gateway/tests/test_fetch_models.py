"""gateway/fetch-models.sh against a local server, with small stand-ins for the models.

The script that runs here is the real one, with only its addresses and checksums replaced.
"""
import hashlib
import http.server
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest

SCRIPT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "fetch-models.sh"))
PARAKEET = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
KOKORO = "kokoro-en-v0_19"
PARAKEET_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
SPEAKER = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"


def archive():
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:bz2") as tar:
        for name in ("model.onnx", "voices.bin", "espeak-ng-data/en_dict"):
            entry = tarfile.TarInfo("%s/%s" % (KOKORO, name))
            entry.size = 5
            tar.addfile(entry, io.BytesIO(b"voice"))
    return data.getvalue()


class Server(http.server.ThreadingHTTPServer):
    def __init__(self, files):
        super().__init__(("127.0.0.1", 0), Handler)
        self.files = files
        self.asked = []     # (file, the byte it was asked to start from)
        self.cut = {}       # file: how many bytes to send before the connection drops
        self.ranges = True


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        server, name = self.server, os.path.basename(self.path)
        data = server.files[name]
        start = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
        start = int(start[1]) if start else 0
        server.asked.append((name, start))
        if not server.ranges:
            start = 0
        if start >= len(data):
            self.send_error(416)
            return
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:server.cut.get(name, len(data))])

    def log_message(self, *args):
        pass


class FetchModelsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.models = os.path.join(folder.name, "models")
        self.files = {name: name.encode() * 100 for name in (*PARAKEET_FILES, SPEAKER, "silero_vad.onnx")}
        self.files[KOKORO + ".tar.bz2"] = archive()
        self.server = Server(dict(self.files))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        with open(SCRIPT) as f:
            script = f.read()
        script, hosts = re.subn(r"https://(github\.com|huggingface\.co)/", "http://127.0.0.1:%d/" % self.server.server_port, script)
        self.assertEqual(hosts, 2)
        pins = re.findall(r"\b[0-9a-f]{64}\b", script)
        self.assertEqual(len(pins), 7)
        for name, data in self.files.items():
            # The pin is the last checksum before the file's name, or before the variable that holds it.
            shown = name.replace(KOKORO, "$KOKORO")
            pin = re.search(r"\b([0-9a-f]{64})\b[^\n]*" + re.escape(shown), script)
            self.assertIsNotNone(pin, name)
            script = script.replace(pin[1], hashlib.sha256(data).hexdigest())
        self.assertFalse([pin for pin in pins if pin in script])
        self.script = os.path.join(folder.name, "fetch-models.sh")
        with open(self.script, "w") as f:
            f.write(script)

    def fetch(self):
        env = {"PATH": os.environ["PATH"], "HOME": os.path.dirname(self.models), "WALKIE_TALKIE_MODELS": self.models}
        self.server.asked.clear()
        return subprocess.run(["/bin/bash", self.script], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60)

    def names(self):
        return [name for name, _ in self.server.asked]

    def read(self, *path):
        with open(os.path.join(self.models, *path), "rb") as f:
            return f.read()

    def assertComplete(self):
        self.assertEqual(sorted(os.listdir(self.models)), sorted([SPEAKER, KOKORO, PARAKEET, "silero_vad.onnx"]))
        for name in PARAKEET_FILES:
            self.assertEqual(self.read(PARAKEET, name), self.files[name])
        self.assertEqual(sorted(os.listdir(os.path.join(self.models, PARAKEET))), sorted(PARAKEET_FILES))
        self.assertEqual(self.read(KOKORO, "espeak-ng-data", "en_dict"), b"voice")
        for name in (SPEAKER, "silero_vad.onnx"):
            self.assertEqual(self.read(name), self.files[name])

    def test_it_installs_every_model_and_a_second_run_downloads_nothing(self):
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertComplete()
        self.assertEqual(sorted(self.names()), sorted(self.files))
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.names(), [])
        self.assertComplete()

    def test_an_install_from_before_is_kept_with_the_files_it_came_with(self):
        os.makedirs(os.path.join(self.models, PARAKEET, "test_wavs"))
        for name in PARAKEET_FILES:
            with open(os.path.join(self.models, PARAKEET, name), "wb") as f:
                f.write(self.files[name])
        self.assertEqual(self.fetch().returncode, 0)
        self.assertFalse(set(self.names()) & set(PARAKEET_FILES))
        self.assertTrue(os.path.isdir(os.path.join(self.models, PARAKEET, "test_wavs")))

    def test_a_wrong_checksum_installs_nothing(self):
        for name in (*PARAKEET_FILES, KOKORO + ".tar.bz2", SPEAKER, "silero_vad.onnx"):
            with self.subTest(name):
                shutil.rmtree(self.models, ignore_errors=True)
                self.server.files = {**self.files, name: b"another export"}
                done = self.fetch()
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("Checksum mismatch for %s" % name, done.stderr)
                self.assertNotIn("Models are ready", done.stdout)
                folder = PARAKEET if name in PARAKEET_FILES else KOKORO if name.startswith(KOKORO) else name
                self.assertFalse(os.path.exists(os.path.join(self.models, folder)))
                self.assertFalse([path for path, _, names in os.walk(self.models) if name + ".part" in names])
        self.server.files = dict(self.files)    # and once the right files are back, the next run installs them
        self.assertEqual(self.fetch().returncode, 0)
        self.assertComplete()

    def test_a_cut_download_leaves_no_model_and_the_next_run_carries_on_from_there(self):
        self.server.cut = {"decoder.int8.onnx": 700}
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.models, PARAKEET)))
        self.server.cut = {}
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(("decoder.int8.onnx", 700), self.server.asked)
        self.assertNotIn("encoder.int8.onnx", self.names())     # it was complete already
        self.assertComplete()

    def test_a_cut_download_starts_over_when_the_server_cant_carry_on(self):
        self.server.cut = {"encoder.int8.onnx": 700}
        self.assertNotEqual(self.fetch().returncode, 0)
        self.server.cut, self.server.ranges = {}, False
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertComplete()

    def test_a_folder_with_a_damaged_or_missing_file_is_replaced(self):
        self.assertEqual(self.fetch().returncode, 0)
        with open(os.path.join(self.models, PARAKEET, "encoder.int8.onnx"), "wb") as f:
            f.write(b"half a fi")
        os.unlink(os.path.join(self.models, PARAKEET, "tokens.txt"))
        self.assertEqual(self.fetch().returncode, 0)
        self.assertComplete()

    def test_unpacking_that_was_interrupted_leaves_no_voice_model_and_the_next_run_recovers(self):
        half = os.path.join(self.models, ".%s.new" % KOKORO, KOKORO)
        os.makedirs(half)
        with open(os.path.join(half, "model.onnx"), "w") as f:
            f.write("vo")
        self.assertEqual(self.fetch().returncode, 0)
        self.assertComplete()
        self.assertEqual(self.read(KOKORO, "model.onnx"), b"voice")


if __name__ == "__main__":
    unittest.main()
