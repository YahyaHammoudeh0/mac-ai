#!/bin/zsh
# Build Righthand.app and install it to ~/Applications. Signed with a stable identity so macOS keeps its permissions.
set -euo pipefail
cd "$(dirname "$0")"
# Installing replaces and restarts the app. In the middle of a call that cuts the meeting in two (two recordings, two
# notes), so it is refused while one is being recorded. RIGHTHAND_NOW=1 (or ./install.sh --now) does it anyway.
if [[ -z ${RIGHTHAND_NOW:-} ]] && curl -s -m 2 http://127.0.0.1:8752/status 2>/dev/null | /usr/bin/python3 -c '
import json, sys
try:
    sys.exit(0 if json.load(sys.stdin).get("live") else 1)
except Exception:
    sys.exit(1)'; then
  print -u2 "Righthand is recording a call right now. Updating would restart it and split the meeting. Run this again after the call, or with --now (RIGHTHAND_NOW=1) to do it anyway."
  exit 3
fi
OUT=build/Righthand.app
rm -rf build && mkdir -p $OUT/Contents/MacOS
swiftc -O -swift-version 5 -parse-as-library -target arm64-apple-macosx14.4 \
  -framework AppKit -framework AVFoundation -framework CoreAudio -framework SwiftUI \
  -framework ScreenCaptureKit -framework Network \
  Righthand.swift Rules.swift Sound.swift UI.swift TypedText.swift Dictation.swift DictationSettings.swift Settings.swift ModelSettings.swift Job.swift Health.swift Todos.swift Before.swift Meetings.swift After.swift People.swift MeetingPlayer.swift Conversations.swift Routines.swift RoutineCard.swift Subtitles.swift Bar.swift Notch.swift Assistant.swift Early.swift Find.swift Context.swift SpeakerFrame.swift CallWindow.swift Hands.swift Guests.swift Overlay.swift -o $OUT/Contents/MacOS/Righthand
cp Info.plist $OUT/Contents/Info.plist
if [[ ! -f AppIcon.icns ]]; then  # generated once, then kept in the repo
  swiftc -O make-icon.swift -o build/make-icon && build/make-icon build/AppIcon.iconset
  iconutil -c icns build/AppIcon.iconset -o AppIcon.icns
fi
mkdir -p $OUT/Contents/Resources && cp AppIcon.icns $OUT/Contents/Resources/
swiftc -O righthand-post.swift -o ../bin/righthand-post
# Signed with the same certificate every time, so macOS keeps the permissions you gave it (see scripts/signing.sh).
[[ -f ~/.config/righthand/machine.env ]] && { set -a; source ~/.config/righthand/machine.env; set +a; }
IDENTITY=$(../scripts/signing.sh) || IDENTITY=-
if [[ $IDENTITY == *@* ]]; then
  codesign --force --sign "${IDENTITY%%@*}" --keychain "${IDENTITY#*@}" $OUT
else
  codesign --force --sign "$IDENTITY" $OUT
fi
DEST=~/Applications/Righthand.app
launchctl bootout gui/$(id -u)/app.righthand.app 2>/dev/null || true
pkill -9 -x Righthand 2>/dev/null || true
rm -rf $DEST && mkdir -p ~/Applications && cp -R $OUT $DEST
echo "installed $DEST (signed: ${IDENTITY%%@*})"
