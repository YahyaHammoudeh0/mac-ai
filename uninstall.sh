#!/bin/zsh
# Remove MacAI from this Mac: stops its services and deletes the app.
#
#   ./uninstall.sh            keeps your settings, meeting notes and downloaded models
#   ./uninstall.sh --all      also deletes settings (~/.config/mac-ai), downloaded models, Python environments,
#                             logs (~/Library/Logs/mac-ai) and what MacAI kept ready (~/Library/Caches/mac-ai)
#
# Your meeting notes in ~/Documents/Meetings are never touched. Neither are the recordings they were written
# from, in ~/Documents/Meetings/.audio: delete that folder yourself if you want them gone.
set -uo pipefail
cd "$(dirname "$0")"
ALL= ; [[ ${1:-} == --all ]] && ALL=1
for svc in $(/usr/bin/python3 scripts/services.py labels); do
  launchctl bootout gui/$(id -u)/$svc 2>/dev/null
  rm -f ~/Library/LaunchAgents/$svc.plist
done
pkill -x MacAI 2>/dev/null
rm -rf ~/Applications/MacAI.app
print "MacAI's services are stopped and the app is removed."
if [[ -n $ALL ]]; then
  ENVF=$HOME/.config/mac-ai/machine.env
  DATA=$(grep '^MACAI_HOME=' $ENVF 2>/dev/null | cut -d= -f2- | tr -d '"')
  [[ -n $DATA && $DATA == "$HOME/Library/Application Support/MacAI" ]] && rm -rf "$DATA"
  security delete-keychain ~/Library/Keychains/macai-signing.keychain-db 2>/dev/null
  rm -rf ~/.config/mac-ai ~/Library/Logs/mac-ai ~/Library/Caches/mac-ai ~/.local/state/mac-ai .venv .venv-llm app/build
  print "Settings, downloaded models, Python environments, logs and caches are deleted."
  print "Kept: ~/Documents/Meetings, with the recordings in its .audio folder."
  print "To withdraw its permissions too: System Settings > Privacy & Security, remove MacAI from each list."
else
  print "Kept: ~/.config/mac-ai (settings), downloaded models, ~/Documents/Meetings. Use --all to delete the first two."
fi
