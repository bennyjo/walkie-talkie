#!/bin/bash
# Downloads the speech models and the speaker model, and checks each against its pinned SHA-256.
# Takes about 1 GB, and needs about 1.5 GB free while downloading. Models go to $WALKIE_TALKIE_MODELS, by default
# ~/.local/share/walkie-talkie/models. Run it again after an interrupted download: it carries on where that one stopped.
set -euo pipefail

MODELS="${WALKIE_TALKIE_MODELS:-$HOME/.local/share/walkie-talkie/models}"
RELEASES=https://github.com/k2-fsa/sherpa-onnx/releases/download
mkdir -p "$MODELS"

# Two runs at once can each see a half-written transcriber and install it. mkdir decides who runs.
# A killed run leaves the folder; a missing or live pid means a run is in it, and a dead pid does not.
lock="$MODELS/.fetch-models.lock"
held=0
release_lock() {
  if [ "$held" = 1 ]; then rm -rf "$lock"; fi
}
trap release_lock EXIT
if ! mkdir "$lock" 2>/dev/null; then
  holder=$(cat "$lock/pid" 2>/dev/null || true)
  if [ -z "$holder" ] || kill -0 "$holder" 2>/dev/null; then
    echo "Another download is already running. Wait for it to finish, then run this again." >&2
    exit 1
  fi
  stale="$lock.stale.$$"
  rm -rf "$stale"
  mv "$lock" "$stale" 2>/dev/null || {
    echo "Another download is already running. Wait for it to finish, then run this again." >&2
    exit 1
  }
  rm -rf "$stale"
  mkdir "$lock" 2>/dev/null || {
    echo "Another download is already running. Wait for it to finish, then run this again." >&2
    exit 1
  }
fi
# A zero file-size limit raises SIGXFSZ, which would end the script before it can see that nothing needs writing.
trap '' XFSZ
echo $$ > "$lock/pid" || true
trap - XFSZ
held=1

cannot_write() {
  echo "Couldn't write the download. Free some space, then run this again." >&2
  exit 23
}

matches() { # sha256 path
  [ -f "$2" ] && echo "$1  $2" | shasum -a 256 -c --status
}

fetch() { # url sha256 path
  local url=$1 sha=$2 path=$3 failed=0
  if matches "$sha" "$path"; then return; fi
  echo "Downloading $(basename "$path")"
  if [ -s "$path.part" ] && ! matches "$sha" "$path.part"; then
    curl -fL --retry 3 -C - -o "$path.part" "$url" || failed=$?
    case $failed in
      0) ;;
      33) rm -f "$path.part" ;;   # the server can't carry on from there, so start over
      23) cannot_write ;;          # the disk filled up while this part was coming
      *) exit "$failed" ;;        # such as no network, or a busy server: keep what came
    esac
  fi
  if [ ! -s "$path.part" ]; then
    failed=0
    curl -fL --retry 3 -o "$path.part" "$url" || failed=$?
    if [ "$failed" -eq 23 ]; then cannot_write; fi
    if [ "$failed" -ne 0 ]; then exit "$failed"; fi
  fi
  if ! matches "$sha" "$path.part"; then
    rm -f "$path.part"
    echo "Checksum mismatch for $(basename "$path"), so it wasn't installed. Run this again. If it goes on, the file changed at its source." >&2
    exit 1
  fi
  mv "$path.part" "$path"
}

# A model made of several files is put together in a hidden folder, and gets its real name only once it's complete.

# The transcriber, as separate files at a fixed revision: the archive in sherpa-onnx's own release was replaced
# with another export, and can be again.
PARAKEET=sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8
PARAKEET_URL=https://huggingface.co/csukuangfj/$PARAKEET/resolve/2bda32ec70b097a55adaa07d9a7173915b43cc78
PARAKEET_FILES=(
  acfc2b4456377e15d04f0243af540b7fe7c992f8d898d751cf134c3a55fd2247:encoder.int8.onnx
  179e50c43d1a9de79c8a24149a2f9bac6eb5981823f2a2ed88d655b24248db4e:decoder.int8.onnx
  3164c13fc2821009440d20fcb5fdc78bff28b4db2f8d0f0b329101719c0948b3:joiner.int8.onnx
  d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d:tokens.txt
)

parakeet_complete() { # folder
  local file
  for file in "${PARAKEET_FILES[@]}"; do
    matches "${file%%:*}" "$1/${file#*:}" || return 1
  done
}

if ! parakeet_complete "$MODELS/$PARAKEET"; then
  mkdir -p "$MODELS/.$PARAKEET.new"
  for file in "${PARAKEET_FILES[@]}"; do
    fetch "$PARAKEET_URL/${file#*:}" "${file%%:*}" "$MODELS/.$PARAKEET.new/${file#*:}"
  done
  if ! parakeet_complete "$MODELS/.$PARAKEET.new"; then
    echo "The transcriber download isn't complete, so it wasn't installed. Run this again." >&2
    exit 1
  fi
  rm -rf "${MODELS:?}/$PARAKEET"
  mv "$MODELS/.$PARAKEET.new" "$MODELS/$PARAKEET"
fi
rm -f "$MODELS/$PARAKEET.tar.bz2" "$MODELS/$PARAKEET.tar.bz2.part"  # left by an earlier version of this script

KOKORO=kokoro-en-v0_19
# The old script treated any folder as finished. A cut unpack can leave one damaged file and still look present.
# The speaker needs all four of these, and each has to hold something.
kokoro_complete() { # folder
  [ -s "$1/model.onnx" ] && [ -s "$1/voices.bin" ] && [ -s "$1/tokens.txt" ] &&
    [ -n "$(ls -A "$1/espeak-ng-data" 2>/dev/null || true)" ]
}
if ! kokoro_complete "$MODELS/$KOKORO"; then
  fetch "$RELEASES/tts-models/$KOKORO.tar.bz2" \
    912804855a04745fa77a30be545b3f9a5d15c4d66db00b88cbcd4921df605ac7 "$MODELS/$KOKORO.tar.bz2"
  echo "Unpacking $KOKORO.tar.bz2"
  rm -rf "$MODELS/.$KOKORO.new"
  mkdir "$MODELS/.$KOKORO.new"
  tar xjf "$MODELS/$KOKORO.tar.bz2" -C "$MODELS/.$KOKORO.new"
  rm -rf "${MODELS:?}/$KOKORO"
  mv "$MODELS/.$KOKORO.new/$KOKORO" "$MODELS/$KOKORO"
  rmdir "$MODELS/.$KOKORO.new"
fi
rm -f "$MODELS/$KOKORO.tar.bz2"

fetch "$RELEASES/asr-models/silero_vad.onnx" \
  9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6 "$MODELS/silero_vad.onnx"

# 3D-Speaker's CAM++, for the speaker check. The release can be uploaded again, so the pin matters.
fetch "$RELEASES/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx" \
  98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5 "$MODELS/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"

echo "Models are ready in $MODELS"
