# Release Walkie Talkie

A release is a tag, `walkie-talkie.apk`, and its checksum, on GitHub. The app is built and signed on the Mac that holds the release key, and the key goes nowhere but your own backup. Run the commands from the root of the repository, all in one terminal, because later steps use what earlier ones set.

People install each release over the last one, so every release must be signed with the same key. Android refuses the new app otherwise, and the only way on is to uninstall the old one and pair again. The `versionCode` comes from the clock, so a later build always installs over an earlier one.

**Back up the key** and its password file somewhere safe and private before the first release. If you lose them, nobody can update the app they have.

**The release certificate's SHA-256:** not filled in yet. Write it here as part of the first release, and compare every later one with it.

1. Change the version in `gateway/pyproject.toml`, `gateway/uv.lock` (`uv lock --project gateway` does it), and `mod/walk-voice/.claude-plugin/plugin.json`. The app takes it from `pyproject.toml`. A gateway test fails if they differ. Run all the [tests](develop.md#build-and-test), and merge.

1. Check out the merged commit, with no changes, remove any app built before, and build. Check that the key file is there first, because `build.sh` makes a new key when it isn't:

   ```sh
   VERSION=0.2.0
   export WALKIE_KEYSTORE=/path/to/release-key.jks
   git fetch origin && git checkout --detach origin/main && git status --short
   rm -f android/out/walkie-talkie.apk android/out/walkie-talkie.apk.version android/out/walkie-talkie.apk.sha256
   ls "$WALKIE_KEYSTORE" "$WALKIE_KEYSTORE.password" && android/build.sh && cat android/out/walkie-talkie.apk.version
   ```

   `git status` must print nothing. The `versionName` must be the version and the commit, with no `-changed`. If there's no version line, nothing was built.

1. Check who signed it. The first command prints the key's certificate, and the second the app's:

   ```sh
   export JAVA_HOME="$(echo "$PWD"/android/.toolchain/jdk/*/Contents/Home)"
   "$JAVA_HOME/bin/keytool" -list -v -keystore "$WALKIE_KEYSTORE" -storepass:file "$WALKIE_KEYSTORE.password" |
     sed -n 's/.*SHA256: //p' | tr -d : | tr A-F a-f
   android/.toolchain/bt/*/apksigner verify --print-certs android/out/walkie-talkie.apk | grep SHA-256
   ```

   The two must be the same, and the same as the one at the top of this page. For the first release, there's none there yet, so add it.

1. Install it over the last release on a phone with `adb install -r android/out/walkie-talkie.apk`, and make a call.

1. Make the checksum, in the folder of the app, so the file names no path:

   ```sh
   (cd android/out && shasum -a 256 walkie-talkie.apk > walkie-talkie.apk.sha256)
   ```

1. Write the release notes in a file outside the repository, with the checksum and the certificate's SHA-256. Then tag the commit you built, and publish:

   ```sh
   git tag -a "v$VERSION" -m "Walkie Talkie $VERSION"
   git push origin "v$VERSION"
   gh release create "v$VERSION" --verify-tag --title "Walkie Talkie $VERSION" --notes-file /path/to/release-notes.md \
     android/out/walkie-talkie.apk android/out/walkie-talkie.apk.sha256
   ```

1. On a phone, open the [latest release](https://github.com/bennyjo/walkie-talkie/releases/latest), and install the app from there.

Keep the file name `walkie-talkie.apk`, because the README names it. If you set `WALKIE_ANDROID_TOOLCHAIN`, look for the JDK and `apksigner` there instead of in `android/.toolchain`.

People who downloaded the app update it by downloading the next release. **Update ready** in the app is for people who build and sign their own: see [Update to a new version](setup.md#update-to-a-new-version).
