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
import time
import unittest

SCRIPT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "fetch-models.sh"))
PARAKEET = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
KOKORO = "kokoro-en-v0_19"
PARAKEET_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
SPEAKER = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"


def archive():
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:bz2") as tar:
        for name in ("model.onnx", "tokens.txt", "espeak-ng-data/en_dict", "voices.bin"):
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
        self.busy = False   # answers 503 to everything
        self.ranges = True


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        server, name = self.server, os.path.basename(self.path)
        data = server.files[name]
        start = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
        start = int(start[1]) if start else 0
        server.asked.append((name, start))
        if server.busy:
            self.send_error(503)
            return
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
        self.assertEqual(len(pins), 8)
        for name, data in self.files.items():
            # The pin is the last checksum before the file's name, or before the variable that holds it.
            shown = name.replace(KOKORO, "$KOKORO")
            pin = re.search(r"\b([0-9a-f]{64})\b[^\n]*" + re.escape(shown), script)
            self.assertIsNotNone(pin, name)
            script = script.replace(pin[1], hashlib.sha256(data).hexdigest())
        voice = re.search(r"\b([0-9a-f]{64})\b[^\n]*voices\.bin", script)
        self.assertIsNotNone(voice, "voices.bin")
        script = script.replace(voice[1], hashlib.sha256(b"voice").hexdigest())
        self.assertFalse([pin for pin in pins if pin in script])
        self.script = os.path.join(folder.name, "fetch-models.sh")
        with open(self.script, "w") as f:
            f.write(script)

    def fetch(self, path=os.environ["PATH"], before=""):
        env = {"PATH": path, "HOME": os.path.dirname(self.models), "WALKIE_TALKIE_MODELS": self.models}
        self.server.asked.clear()
        return subprocess.run(["/bin/bash", "-c", before + 'exec /bin/bash "$0"', self.script], env=env, stdin=subprocess.DEVNULL, capture_output=True,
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
        self.assertEqual(self.read(KOKORO, "tokens.txt"), b"voice")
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

    def test_a_busy_server_costs_nothing_that_already_came(self):
        self.server.cut = {"encoder.int8.onnx": 700}
        self.assertNotEqual(self.fetch().returncode, 0)
        self.server.cut, self.server.busy = {}, True
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assertEqual(set(self.server.asked), {("encoder.int8.onnx", 700)})
        self.server.busy = False
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.server.asked[0], ("encoder.int8.onnx", 700))
        self.assertComplete()

    def test_a_partial_download_longer_than_the_file_is_thrown_away(self):
        staging = os.path.join(self.models, ".%s.new" % PARAKEET)
        os.makedirs(staging)
        with open(os.path.join(staging, "encoder.int8.onnx.part"), "wb") as f:
            f.write(b"x" * 5000)
        self.assertNotEqual(self.fetch().returncode, 0)     # the server has nothing past that, so the pin catches it
        self.assertEqual(self.fetch().returncode, 0)
        self.assertComplete()

    def test_a_script_that_cant_write_files_leaves_the_models_in_use_alone(self):
        self.assertEqual(self.fetch().returncode, 0)
        done = self.fetch(before="ulimit -f 0; ")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertComplete()
        # One file is damaged, so there's something to replace, but the replacement can't be written.
        with open(os.path.join(self.models, PARAKEET, "tokens.txt"), "wb") as f:
            f.write(b"damaged")
        self.assertNotEqual(self.fetch(before="ulimit -f 0; ").returncode, 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.models, PARAKEET))), sorted(PARAKEET_FILES))
        self.assertEqual(self.read(PARAKEET, "encoder.int8.onnx"), self.files["encoder.int8.onnx"])

    def test_unpacking_that_stops_halfway_names_no_voice_model_and_leaves_nothing_behind(self):
        stand_in = os.path.join(os.path.dirname(self.models), "bin")
        os.makedirs(stand_in)
        with open(os.path.join(stand_in, "tar"), "w") as f:     # unpacks, leaves a file of its own, and fails
            f.write('#!/bin/sh\n/usr/bin/tar "$@"\ntouch "$4/%s/half-written"\nexit 1\n' % KOKORO)
        os.chmod(os.path.join(stand_in, "tar"), 0o755)
        self.assertNotEqual(self.fetch(path=stand_in + ":" + os.environ["PATH"]).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.models, KOKORO)))
        self.assertTrue(os.path.exists(os.path.join(self.models, ".%s.new" % KOKORO, KOKORO, "half-written")))
        self.assertEqual(self.fetch().returncode, 0)
        self.assertEqual(self.names(), ["silero_vad.onnx", SPEAKER])    # the archive was whole, so it isn't fetched again
        self.assertEqual(sorted(os.listdir(os.path.join(self.models, KOKORO))),
                         ["espeak-ng-data", "model.onnx", "tokens.txt", "voices.bin"])
        self.assertComplete()

    def test_a_second_download_at_the_same_time_installs_nothing_of_its_own(self):
        stand_in = os.path.join(os.path.dirname(self.models), "bin")
        os.makedirs(stand_in)
        with open(os.path.join(stand_in, "curl"), "w") as f:
            f.write('#!/bin/sh\ntouch "$HOME/curl-started"\nsleep 2\nexec /usr/bin/curl "$@"\n')
        os.chmod(os.path.join(stand_in, "curl"), 0o755)
        env = {"PATH": stand_in + ":" + os.environ["PATH"], "HOME": os.path.dirname(self.models),
               "WALKIE_TALKIE_MODELS": self.models}
        first = subprocess.Popen(["/bin/bash", self.script], env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(first.kill)
        started = os.path.join(os.path.dirname(self.models), "curl-started")
        for _ in range(50):
            if os.path.exists(started):
                break
            time.sleep(0.05)
        else:
            self.fail("the first download never started")
        second = self.fetch()
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("Another download is already running. Wait for it to finish, then run this again. If it isn't, remove %s and run this again."
                      % os.path.join(self.models, ".fetch-models.lock"), second.stderr)
        _, err = first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, err)
        self.assertComplete()
        self.assertFalse(os.path.exists(os.path.join(self.models, ".fetch-models.lock")))

    def test_a_lock_left_by_a_dead_run_does_not_block_the_next(self):
        gone = subprocess.Popen(["/bin/sleep", "0"])
        gone.wait()
        os.makedirs(self.models)
        os.symlink(str(gone.pid), os.path.join(self.models, ".fetch-models.lock"))
        self.assertEqual(self.fetch().returncode, 0)
        self.assertComplete()
        self.assertFalse(os.path.lexists(os.path.join(self.models, ".fetch-models.lock")))

    def test_a_start_that_loses_the_lock_to_a_live_run_stops(self):
        holder = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(lambda: (holder.kill(), holder.wait()))
        stand_in = os.path.join(os.path.dirname(self.models), "bin")
        os.makedirs(stand_in)
        with open(os.path.join(stand_in, "ln"), "w") as f:
            f.write("#!/bin/sh\nif [ \"$1\" = -s ]; then /bin/ln -s %d \"$3\"; fi\nexec /bin/ln \"$@\"\n" % holder.pid)
        os.chmod(os.path.join(stand_in, "ln"), 0o755)
        done = self.fetch(path=stand_in + ":" + os.environ["PATH"])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Another download is already running. Wait for it to finish, then run this again. If it isn't, remove %s and run this again."
                      % os.path.join(self.models, ".fetch-models.lock"), done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.models, PARAKEET)))

    def test_a_models_folder_that_refuses_new_entries_does_not_claim_another_download(self):
        self.assertEqual(self.fetch().returncode, 0)
        os.chmod(self.models, 0o555)
        self.addCleanup(os.chmod, self.models, 0o755)
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("Another download", done.stderr)
        os.chmod(self.models, 0o755)
        os.remove(os.path.join(self.models, "silero_vad.onnx"))
        os.chmod(self.models, 0o555)
        done = self.fetch()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Free some space", done.stderr)
        self.assertNotIn("Another download", done.stderr)

    def test_a_voice_folder_with_one_cut_file_is_not_treated_as_ready(self):
        folder = os.path.join(self.models, KOKORO)
        os.makedirs(os.path.join(folder, "espeak-ng-data"))
        for name in ("model.onnx", "tokens.txt", "espeak-ng-data/en_dict"):
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b"voice")
        with open(os.path.join(folder, "voices.bin"), "wb") as f:
            f.write(b"cut")
        done = self.fetch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(KOKORO + ".tar.bz2", self.names())
        self.assertEqual(self.read(KOKORO, "voices.bin"), b"voice")
        self.assertComplete()

    def test_an_incomplete_staged_transcriber_is_not_installed_and_says_so(self):
        self.assertEqual(self.fetch().returncode, 0)
        with open(os.path.join(self.models, PARAKEET, "encoder.int8.onnx"), "wb") as f:
            f.write(b"keep-me")
        stand_in = os.path.join(os.path.dirname(self.models), "bin")
        os.makedirs(stand_in)
        with open(os.path.join(stand_in, "curl"), "w") as f:
            f.write("""#!/bin/sh
/usr/bin/curl "$@"
out=
prev=
for arg in "$@"; do
  if [ "$prev" = "-o" ]; then out=$arg; fi
  prev=$arg
done
dir=$(dirname "$out")
# The file is still the .part when curl returns. The other three are already in place by then.
if [ "$out" = "$dir/tokens.txt.part" ] && [ -f "$dir/encoder.int8.onnx" ] && [ -f "$dir/decoder.int8.onnx" ] && [ -f "$dir/joiner.int8.onnx" ]; then
  rm -f "$dir/encoder.int8.onnx"
fi
""")
        os.chmod(os.path.join(stand_in, "curl"), 0o755)
        done = self.fetch(path=stand_in + ":" + os.environ["PATH"])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("The transcriber download isn't complete, so it wasn't installed.", done.stderr)
        self.assertEqual(self.read(PARAKEET, "encoder.int8.onnx"), b"keep-me")

    def test_a_write_failure_says_to_free_some_space(self):
        stand_in = os.path.join(os.path.dirname(self.models), "bin")
        os.makedirs(stand_in)
        with open(os.path.join(stand_in, "curl"), "w") as f:
            f.write("#!/bin/sh\nexit 23\n")
        os.chmod(os.path.join(stand_in, "curl"), 0o755)
        done = self.fetch(path=stand_in + ":" + os.environ["PATH"])
        self.assertEqual(done.returncode, 23)
        self.assertIn("Free some space, then run this again.", done.stderr)
        self.assertNotIn("Models are ready", done.stdout)


if __name__ == "__main__":
    unittest.main()
