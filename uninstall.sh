#!/bin/zsh
# Remove Righthand from this Mac: stops its services and deletes the app.
#
#   ./uninstall.sh            keeps your settings, meeting notes and downloaded models
#   ./uninstall.sh --all      also deletes settings (~/.config/righthand), downloaded models, Python environments,
#                             logs (~/Library/Logs/righthand) and what Righthand kept ready (~/Library/Caches/righthand)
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
pkill -x Righthand 2>/dev/null
rm -rf ~/Applications/Righthand.app
[[ -L ~/.local/bin/righthand ]] && rm -f ~/.local/bin/righthand
[[ -L ~/.local/bin/righthand-mcp ]] && rm -f ~/.local/bin/righthand-mcp
rm -f ~/Library/Application\ Support/Righthand/righthand-mcp
print "Righthand's services are stopped and the app is removed."
if [[ -n $ALL ]]; then
  ENVF=$HOME/.config/righthand/machine.env
  DATA=$(grep '^RIGHTHAND_HOME=' $ENVF 2>/dev/null | cut -d= -f2- | tr -d '"')
  [[ -n $DATA && $DATA == "$HOME/Library/Application Support/Righthand" ]] && rm -rf "$DATA"
  rm -f ~/Library/"Application Support"/Righthand/{conversations.json,settings.log,settings.plist,update.log,update.plist,installed,updates-seen.json}
  if [[ -f ~/.config/righthand/release-key ]]; then   # whoever puts out versions: without it no copy can be updated any more
    mkdir -p -m 700 ~/righthand-release-key && mv -n ~/.config/righthand/release-key* ~/righthand-release-key/ || { print -u2 "The release key could not be moved out of ~/.config/righthand, so nothing more was deleted."; exit 1; }
    print "The key that versions are signed with is now in ~/righthand-release-key."
  fi
  security delete-keychain ~/Library/Keychains/righthand-signing.keychain-db 2>/dev/null
  rm -rf ~/.config/righthand ~/Library/Logs/righthand ~/Library/Caches/righthand ~/.local/state/righthand .venv .venv-llm app/build
  print "Settings, downloaded models, Python environments, logs and caches are deleted."
  print "Kept: ~/Documents/Meetings, with the recordings in its .audio folder."
  print "To withdraw its permissions too: System Settings > Privacy & Security, remove Righthand from each list."
else
  print "Kept: ~/.config/righthand (settings, what it remembers), recent conversations, downloaded models, ~/Documents/Meetings. Use --all to delete all but the last."
fi
