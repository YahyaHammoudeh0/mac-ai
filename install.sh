#!/bin/zsh
# Install or update Righthand on this Mac.
#
#   ./install.sh                 first time: asks which model to use, downloads what is needed, builds and starts
#                                later: rebuilds and restarts with the settings already chosen
#   ./install.sh --reconfigure   choose the model again
#   ./install.sh --yes           take the recommended choice for this Mac without asking
#   ./install.sh --model 2       choose model 1, 2 or 3 (see the question below) without being asked
#   ./install.sh --assistant claude-code    a paid model for Ask Righthand: claude-code (your Claude subscription),
#                                codex (your ChatGPT subscription) or anthropic-key (an API key, billed by use).
#                                With --model 1 or 2 the rest stays on this Mac; with --model 3 it does everything.
#   ./install.sh --assistant-model opus     which Claude: haiku, sonnet or opus (always the newest), or exactly one: claude-opus-5-6
#   ./install.sh --no-start      prepare everything but do not build the app or start the services
#   ./install.sh --now           update even while a call is being recorded (it splits that meeting in two)
#   ./install.sh --settings      apply machine.env as it stands: set up what its model needs and restart the
#                                services that use it; the app is not rebuilt. Settings > Model runs this.
#
# What it sets up:
#   Righthand.app            the menu-bar app (~/Applications), built here from source
#   app.righthand.llm        the model's front door            127.0.0.1:8750
#   app.righthand.speech     dictation and meeting transcripts  127.0.0.1:8752
#   app.righthand.agent      the assistant and its tools        127.0.0.1:8753
#   app.righthand.assistant  only where a paid model is chosen  127.0.0.1:8757
# Settings for this Mac live in ~/.config/righthand/machine.env; logs in ~/Library/Logs/righthand/.
set -euo pipefail
cd "$(dirname "$0")"
REPO=$PWD
CONF=$HOME/.config/righthand
ENVF=$CONF/machine.env
OMLX_VERSION=${RIGHTHAND_OMLX_VERSION:-0.8.6rc2}   # the version Righthand is tested with
OMLX_SHA256=ad9eff2bc548c1544a285ef6f43e092ce34e21dfced991ef73a1b9eba38a4714   # of that version's wheel
UV_VERSION=0.11.16                             # the installer for it is fetched by version, not "latest"

RECONFIGURE= ; YES= ; MODEL_CHOICE= ; NO_START= ; ASSISTANT= ; ASSISTANT_MODEL= ; SETTINGS=
while (( $# )); do
  a=$1; shift
  case $a in
    --reconfigure) RECONFIGURE=1 ;;
    --yes|-y) YES=1 ;;
    --model) MODEL_CHOICE=${1:-}; shift || true ;;
    --assistant) ASSISTANT=${1:-}; shift || true ;;
    --assistant-model) ASSISTANT_MODEL=${1:-}; shift || true ;;
    --no-start) NO_START=1 ;;
    --settings) SETTINGS=1 ;;
    --now) export RIGHTHAND_NOW=1 ;;
    -h|--help) sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) print -u2 "unknown option: $a"; exit 2 ;;
  esac
done

# Updating restarts Righthand. In the middle of a call that would split the meeting, so it waits for a better moment.
if [[ -z ${RIGHTHAND_NOW:-} && -z $NO_START ]] && curl -s -m 2 http://127.0.0.1:8752/status 2>/dev/null | /usr/bin/python3 -c '
import json, sys
try:
    sys.exit(0 if json.load(sys.stdin).get("live") else 1)
except Exception:
    sys.exit(1)'; then
  print -u2 "Righthand is recording a call right now. Updating would restart it and split the meeting in two."
  print -u2 "Run ./install.sh again after the call, or ./install.sh --now to update anyway."
  exit 3
fi

say()  { print -P "%B==>%b $*"; }
warn() { print -P "%F{yellow}Note:%f $*"; }
die()  { print -u2 -P "%F{red}Cannot continue:%f $*"; exit 1; }
ask()  { # ask <question> <default> -> $REPLY
  if [[ -n $YES ]]; then REPLY=$2; return; fi
  print -n -P "$1 [%B$2%b] "; read -r REPLY || true; [[ -n $REPLY ]] || REPLY=$2
}

# ------------------------------------------------------------------ what this Mac is
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || die "Righthand needs a Mac with Apple silicon (M1 or later)."
OS_MAJOR=$(sw_vers -productVersion | cut -d. -f1)
(( OS_MAJOR >= 15 )) || die "Righthand needs macOS 15 or later (this is $(sw_vers -productVersion))."
if ! xcode-select -p >/dev/null 2>&1 || ! command -v swiftc >/dev/null 2>&1; then
  xcode-select --install >/dev/null 2>&1 || true
  die "Apple's command line tools are needed to build the app. A window to install them has opened; run ./install.sh again when it has finished."
fi
RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
/usr/bin/python3 scripts/migrate_from_macai.py   # an install under this project's earlier name is carried over
mkdir -p "$CONF" "$HOME/Library/Logs/righthand"
chmod 700 "$CONF" "$HOME/Library/Logs/righthand"   # settings, keys and logs of what you asked: for your account only

# ------------------------------------------------------------------ settings for this Mac
[[ -z $SETTINGS || -f $ENVF ]] || die "Righthand is not set up on this Mac yet: run ./install.sh first."
if [[ ! -f $ENVF || -n $RECONFIGURE ]]; then
  DATA="$HOME/Library/Application Support/Righthand"
  say "This Mac has $RAM_GB GB of memory. Which model should Righthand use?"
  print "  1) Qwen4 35B on this Mac    best and fully private; wants 48 GB of memory or more; 31 GB download"
  print "  2) Qwen3.5 9B on this Mac   fully private; wants 16 GB or more; 6 GB download; much less able:"
  print "                              fine for moving around and simple questions, unreliable beyond that"
  print "  3) A model in the cloud     works on any Mac: Claude or ChatGPT on your subscription, or a service with a key."
  print "                              Your questions, what is on your screen when you ask, what Righthand looks up"
  print "                              to answer (notes, GitHub) and the text of your meetings go to that service."
  if (( RAM_GB >= 48 )); then rec=1; elif (( RAM_GB >= 24 )); then rec=2; else rec=3; fi
  if [[ -n $MODEL_CHOICE ]]; then choice=$MODEL_CHOICE; else ask "Choice (1, 2 or 3)" $rec; choice=$REPLY; fi
  put() { print -r -- "$1=\"$2\"" >> $ENVF; }   # quoted: the folder names have spaces in them
  find_tool() {  # find_tool <command> <path already chosen>: where that command line tool is, or nothing
    local t=${2:-$(command -v $1 2>/dev/null || true)}
    [[ -z $t && -x $HOME/.local/bin/$1 ]] && t=$HOME/.local/bin/$1
    print -r -- "$t"
  }
  ask_assistant() {  # a paid model for the assistant: which, and how it is reached -> $via, $amodel
    local claude=$(find_tool claude "${RIGHTHAND_CLAUDE_CODE_BIN:-}") codex=$(find_tool codex "${RIGHTHAND_CODEX_BIN:-}") key= d=c
    via=$ASSISTANT; amodel=$ASSISTANT_MODEL
    if [[ -z $via ]]; then
      local has_claude="not installed here" has_codex="not installed here"
      [[ -n $claude ]] && has_claude="found here"
      [[ -n $codex ]] && has_codex="found here"
      print "  a) Claude, on your Claude subscription (Pro or Max), through Claude Code ($has_claude)"
      print "  b) ChatGPT, on your ChatGPT subscription, through Codex ($has_codex)"
      print "  c) Claude, with an Anthropic API key, billed by use"
      print "     With a or b nothing is billed by use: it counts against your plan's limits. Righthand runs the tool you"
      print "     installed and signed in to, and never sees the sign-in. Whether your plan's terms allow this use is"
      print "     for you to judge."
      if [[ -n $claude ]]; then d=a; elif [[ -n $codex ]]; then d=b; fi
      ask "Which (a, b or c)" $d
      case $REPLY in a) via=claude-code ;; b) via=codex ;; *) via=anthropic-key ;; esac
    fi
    case $via in
      claude-code)
        if [[ -n $claude ]]; then put RIGHTHAND_CLAUDE_CODE_BIN "$claude"
        else warn "Claude Code was not found. Install it, sign in (run: claude, then /login), and run ./install.sh again."; fi
        # the sign-in this shell uses, where a Mac has several
        if [[ -n ${CLAUDE_CONFIG_DIR:-} ]]; then put RIGHTHAND_CLAUDE_CODE_CONFIG_DIR "$CLAUDE_CONFIG_DIR"; fi ;;
      codex)
        if [[ -n $codex ]]; then put RIGHTHAND_CODEX_BIN "$codex"
        else warn "Codex was not found. Install it, sign in (run: codex login), and run ./install.sh again."; fi ;;
      anthropic-key)
        if [[ -s $CONF/anthropic-api-key ]]; then
          print "Using the Anthropic key already in $CONF/anthropic-api-key."
        elif [[ -z $YES && -z $ASSISTANT ]]; then
          print -n "Your Anthropic API key (not shown; stored in $CONF/anthropic-api-key, readable only by you): "
          read -rs key || true; print
          if [[ -n $key ]]; then ( umask 077; print -r -- "$key" > $CONF/anthropic-api-key ); chmod 600 $CONF/anthropic-api-key; fi
        fi
        [[ -s $CONF/anthropic-api-key ]] || warn "no Anthropic key yet: put it in $CONF/anthropic-api-key (one line) and run ./install.sh again." ;;
      *) rm -f $ENVF; die "--assistant takes claude-code, codex or anthropic-key." ;;
    esac
    if [[ $via != codex ]]; then  # Codex uses the model your ChatGPT plan offers, unless --assistant-model names one
      if [[ -z $amodel ]]; then
        print "  a) Claude Haiku    cheapest; did the everyday tasks it was tried on"
        print "  b) Claude Sonnet   more able"
        print "  c) Claude Opus     most able; what Righthand is used with on a subscription"
        print "     Always the newest of its kind. Settings > Model has all of them."
        if [[ $via == claude-code ]]; then ask "Claude model (a, b or c)" c; else ask "Claude model (a, b or c)" a; fi
        amodel=$REPLY
      fi
      case $amodel in
        a|haiku) amodel=haiku ;; b|sonnet) amodel=sonnet ;; c|opus) amodel=opus ;; fable) ;;
        claude-*) ;;
        *) rm -f $ENVF; die "choose haiku, sonnet or opus." ;;
      esac
    fi
    put RIGHTHAND_ASSISTANT_VIA "$via"
    if [[ -n $amodel ]]; then put RIGHTHAND_ASSISTANT_MODEL "$amodel"; fi
  }
  print "# Righthand's settings for this Mac. Written by install.sh; edit and run ./install.sh to apply." > $ENVF
  put RIGHTHAND_HOME "$DATA"
  put HF_HUB_CACHE "$DATA/hf"
  put RIGHTHAND_BATCH_ASR_MODEL "$DATA/speech/whisper-large-v3-turbo"
  case $choice in
    1|2)
      if [[ $choice == 1 ]]; then repo=Jundot/Qwen4-35B-A3B-oQ3h-mtp; else repo=mlx-community/Qwen3.5-9B-4bit; fi
      (( choice == 1 && RAM_GB < 48 )) && warn "this model wants more memory than this Mac has; it may be slow or fail to load."
      put RIGHTHAND_LLM_HF_REPO "$repo"
      put RIGHTHAND_LLM_LOCAL_MODEL "${repo#*/}"
      put RIGHTHAND_OMLX_MODEL_DIR "$DATA/models"
      put RIGHTHAND_OMLX_CACHE_DIR "$DATA/kv-cache"
      # keep the model in memory where there is room to spare; elsewhere let it go after 15 idle minutes
      if (( RAM_GB >= 64 )); then put RIGHTHAND_LLM_IDLE_SECONDS 0; else put RIGHTHAND_LLM_IDLE_SECONDS 900; fi
      # Ask Righthand alone can run on a paid model, with everything else staying on this Mac's model
      REPLY=n
      if [[ -n $ASSISTANT ]]; then
        REPLY=y
      elif [[ -z $MODEL_CHOICE ]]; then
        print
        print "Ask Righthand (the assistant in the notch) can use Claude or ChatGPT instead of the model on this Mac: on a"
        print "subscription you already have, or with an API key. They are much more able at long tasks. What you ask,"
        print "what is on your screen when you ask, and what it looks up to answer (notes, past meetings, GitHub) then"
        print "go to that company. Dictation and meeting notes stay on this Mac either way."
        ask "Use one for Ask Righthand? (y or n)" n
      fi
      if [[ $REPLY == [yY]* ]]; then
        ask_assistant
        put RIGHTHAND_ASSISTANT_URL "http://127.0.0.1:8757/v1/chat/completions"
      fi ;;
    3)
      if [[ -n $ASSISTANT ]]; then
        REPLY=a
      else
        print "  a) Claude or ChatGPT    on a subscription you already have, or with an Anthropic API key"
        print "  b) Ollama Cloud         https://ollama.com/v1"
        print "  c) OpenAI               https://api.openai.com/v1"
        print "  d) OpenRouter           https://openrouter.ai/api/v1"
        print "  e) another OpenAI-compatible address"
        ask "Service (a to e)" a
      fi
      if [[ $REPLY == a ]]; then
        # these speak their own protocols: a small adapter on this Mac (llm/) stands in between
        ask_assistant
        put RIGHTHAND_LLM_CLOUD_URL "http://127.0.0.1:8757/v1"
        put RIGHTHAND_LLM_CLOUD_MODEL "as-chosen"
      else
        case $REPLY in
          b) url=https://ollama.com/v1 ;; c) url=https://api.openai.com/v1 ;; d) url=https://openrouter.ai/api/v1 ;;
          *) ask "Address (ending in /v1)" "https://"; url=$REPLY ;;
        esac
        ask "Model name as that service calls it (it must accept pictures and tool calls)" ""
        [[ -n $REPLY ]] || die "a model name is needed."
        model=$REPLY
        print -n "Your key for that service (not shown; stored in $CONF/cloud-key, readable only by you): "
        read -rs key || true; print
        if [[ -n $key ]]; then ( umask 077; print -r -- "$key" > $CONF/cloud-key ); chmod 600 $CONF/cloud-key; fi
        put RIGHTHAND_LLM_CLOUD_URL "$url"
        put RIGHTHAND_LLM_CLOUD_MODEL "$model"
      fi ;;
    *) rm -f $ENVF; die "choose 1, 2 or 3." ;;
  esac
  chmod 600 $ENVF
  say "Settings written to $ENVF"
fi
set -a; source $ENVF; set +a

# ------------------------------------------------------------------ Python and its packages
# A Python of your own for a service (RIGHTHAND_PYTHON, RIGHTHAND_LLM_PYTHON, RIGHTHAND_OMLX_BIN in machine.env) is left alone.
need_uv=
[[ -z ${RIGHTHAND_PYTHON:-} && -z $SETTINGS ]] && need_uv=1
[[ -z ${RIGHTHAND_LLM_CLOUD_URL:-} && -z ${RIGHTHAND_OMLX_BIN:-} && ( -z $SETTINGS || ! -x .venv-llm/bin/omlx ) ]] && need_uv=1
if [[ -n $need_uv ]] && ! command -v uv >/dev/null 2>&1; then
  export PATH="$HOME/.local/bin:$PATH"
  if ! command -v uv >/dev/null 2>&1; then
    say "Installing uv (it fetches Python and packages; goes to ~/.local/bin)"
    curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | sh
  fi
  command -v uv >/dev/null 2>&1 || die "uv could not be installed. Install it from https://docs.astral.sh/uv/ and run this again."
fi
if [[ -z ${RIGHTHAND_PYTHON:-} ]]; then
  if [[ -z $SETTINGS ]]; then  # a change of model changes none of this
    if [[ ! -x .venv/bin/python ]]; then say "Setting up Python for the assistant and speech (.venv)"; uv venv --quiet --python 3.12 .venv; fi
    uv pip install --quiet --python .venv/bin/python -r requirements.txt
  fi
  PY=$REPO/.venv/bin/python
else
  PY=$RIGHTHAND_PYTHON
  [[ -x $PY ]] || die "RIGHTHAND_PYTHON in $ENVF points to $PY, which is not there."
fi
if [[ -z ${RIGHTHAND_LLM_CLOUD_URL:-} && -z ${RIGHTHAND_OMLX_BIN:-} ]]; then
  if [[ ! -x .venv-llm/bin/omlx ]]; then
    say "Setting up the model server (oMLX $OMLX_VERSION, .venv-llm)"
    uv venv --quiet --python 3.13 .venv-llm
    whl="https://github.com/jundot/omlx/releases/download/v$OMLX_VERSION/omlx-$OMLX_VERSION-cp313-cp313-macosx_15_0_universal2.whl"
    [[ $OMLX_VERSION == 0.8.6rc2 ]] && whl="$whl#sha256=$OMLX_SHA256"   # refused if the file is not the one tested
    uv pip install --quiet --python .venv-llm/bin/python "$whl"
  fi
fi

# ------------------------------------------------------------------ models
hf() { HF_HUB_OFFLINE=0 HF_HUB_DISABLE_TELEMETRY=1 "$(dirname $PY)/hf" "$@" 2> >(grep -v "^Hint:\|unauthenticated requests" >&2); }
if [[ -x "$(dirname $PY)/hf" && -z ${RIGHTHAND_SKIP_DOWNLOADS:-} ]]; then
  export HF_HUB_CACHE=${HF_HUB_CACHE:-$HOME/.cache/huggingface/hub}
  [[ -n $SETTINGS ]] || say "Speech models (about 2.5 GB the first time)"
  [[ -n $SETTINGS ]] || hf download mlx-community/Qwen3-ASR-1.7B-8bit >/dev/null
  [[ -n $SETTINGS ]] || hf download mlx-community/silero-vad >/dev/null
  # tells the other people on a call apart by voice in the notes (42 MB; SpeechBrain's ECAPA, licence Apache 2.0)
  [[ -n $SETTINGS ]] || hf download aufklarer/SpeechBrain-ECAPA-VoxCeleb-20M-MLX model.safetensors >/dev/null ||
    warn "the model that tells speakers apart could not be fetched; meeting notes will say Others for everyone else on a call."
  if [[ -z $SETTINGS && -n ${RIGHTHAND_BATCH_ASR_MODEL:-} && ! -f $RIGHTHAND_BATCH_ASR_MODEL/weights.safetensors ]]; then
    # the model that writes up finished meetings: its weights for MLX, plus the original's tokenizer files
    ( hf download mlx-community/whisper-large-v3-turbo --local-dir "$RIGHTHAND_BATCH_ASR_MODEL" >/dev/null &&
      hf download openai/whisper-large-v3-turbo added_tokens.json generation_config.json merges.txt normalizer.json \
        preprocessor_config.json special_tokens_map.json tokenizer.json tokenizer_config.json vocab.json \
        --local-dir "$RIGHTHAND_BATCH_ASR_MODEL" >/dev/null ) ||
      warn "the meeting-notes speech model could not be fetched; meetings will be written up with the dictation model instead."
  fi
  if [[ -n ${RIGHTHAND_LLM_HF_REPO:-} ]]; then
    dest="$RIGHTHAND_OMLX_MODEL_DIR/${RIGHTHAND_LLM_LOCAL_MODEL}"
    if [[ ! -f $dest/config.json ]] || ! "$PY" -I -c "
import json, sys
from pathlib import Path
d = Path(sys.argv[1])
try:
    files = set(json.loads((d / 'model.safetensors.index.json').read_text())['weight_map'].values())
except (OSError, ValueError, KeyError):
    files = {'model.safetensors'}
sys.exit(0 if all((d / f).exists() for f in files) else 1)" "$dest"; then
      say "Downloading the model $RIGHTHAND_LLM_HF_REPO (large; it resumes if interrupted)"
      mkdir -p "$dest"
      hf download "$RIGHTHAND_LLM_HF_REPO" --local-dir "$dest"
    fi
  fi
fi

# ------------------------------------------------------------------ the app and the services
if [[ -n $NO_START ]]; then say "Prepared. Run ./install.sh to build the app and start it."; exit 0; fi
if [[ -z $SETTINGS ]]; then
  say "Building Righthand.app"
  app/build.sh
fi
say "Starting the services"
U=gui/$(id -u)
LABELS=($(/usr/bin/python3 scripts/services.py labels))
# a change of model: only the services that use the model; the app, speech and the tools folder keep running
[[ -z $SETTINGS ]] || LABELS=(app.righthand.llm app.righthand.assistant app.righthand.agent)
for svc in $LABELS; do launchctl bootout $U/$svc 2>/dev/null || true; done
for svc in $LABELS; do  # stopping takes a moment (a model has to let go of its memory)
  for i in {1..80}; do launchctl print $U/$svc >/dev/null 2>&1 || break; sleep 0.5; done
done
for svc in $(/usr/bin/python3 scripts/services.py write); do
  (( ${LABELS[(Ie)$svc]} )) || continue
  ok=
  for try in 1 2 3 4 5; do
    launchctl bootstrap $U ~/Library/LaunchAgents/$svc.plist 2>/dev/null && { ok=1; break; }
    launchctl print $U/$svc >/dev/null 2>&1 && { ok=1; break; }  # it is loaded already
    sleep 2
  done
  [[ -n $ok ]] || warn "could not start $svc; see ~/Library/Logs/righthand/ and try: launchctl bootstrap $U ~/Library/LaunchAgents/$svc.plist"
done

if [[ -n $SETTINGS ]]; then say "Done"; exit 0; fi
# what is installed now, for Check for Updates (scripts/update.py)
mkdir -p ~/Library/"Application Support"/Righthand
git rev-parse HEAD > ~/Library/"Application Support"/Righthand/installed 2>/dev/null || rm -f ~/Library/"Application Support"/Righthand/installed
# the `righthand` command (doctor, ask, todos ...), unless something else of that name is there already
# Other agents start this one (docs/COMPUTER-USE.md). A copy on the inner disk: an app that starts a program from another
# disk makes macOS ask about that disk.
mkdir -p ~/Library/Application\ Support/Righthand ~/.local/bin
cp agent/computer_mcp.py ~/Library/Application\ Support/Righthand/righthand-mcp && chmod 755 ~/Library/Application\ Support/Righthand/righthand-mcp
if [[ ! -e ~/.local/bin/righthand-mcp || -L ~/.local/bin/righthand-mcp ]]; then ln -sf ~/Library/Application\ Support/Righthand/righthand-mcp ~/.local/bin/righthand-mcp; fi
if [[ ! -e ~/.local/bin/righthand || -L ~/.local/bin/righthand ]]; then mkdir -p ~/.local/bin && ln -sf "$PWD/bin/righthand" ~/.local/bin/righthand; fi
print
say "Righthand is installed. Look for its icon in the menu bar."
cat <<'EOF'

A window opens for the permissions macOS asks for. Righthand cannot work without them:
  Microphone                    dictation and meeting notes
  Accessibility                 the dictation key, and clicking and typing for you
  Screen Recording              seeing your screen when you ask
  System Audio Recording        the other side of calls
  "Righthand wants to control ..."  asked once per app, the first time it works in that app
Settings are in the menu bar icon > Settings. Who you are (so answers fit you): ~/.config/righthand/copilot-context.md
GitHub is off until you press Connect in Settings > Connections.

Try it: double-tap Right Option and type a question, or hold Right Option and speak to dictate.
Something not working: ~/.local/bin/righthand doctor
Logs: ~/Library/Logs/righthand/     Remove everything: ./uninstall.sh
EOF
