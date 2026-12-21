#!/bin/zsh
# Install or update MacAI on this Mac.
#
#   ./install.sh                 first time: asks which model to use, downloads what is needed, builds and starts
#                                later: rebuilds and restarts with the settings already chosen
#   ./install.sh --reconfigure   choose the model again
#   ./install.sh --yes           take the recommended choice for this Mac without asking
#   ./install.sh --model 2       choose model 1, 2 or 3 (see the question below) without being asked
#   ./install.sh --claude haiku  with --model 1 or 2: Ask MacAI on Claude (haiku, sonnet or opus), the rest on this Mac
#                                with --model 3: Claude as the cloud model for everything
#   ./install.sh --claude opus --claude-via subscription
#                                Claude through Claude Code on your Claude plan instead of an API key
#   ./install.sh --no-start      prepare everything but do not build the app or start the services
#   ./install.sh --now           update even while a call is being recorded (it splits that meeting in two)
#
# What it sets up:
#   MacAI.app            the menu-bar app (~/Applications), built here from source
#   app.macai.llm        the model's front door            127.0.0.1:8750
#   app.macai.speech     dictation and meeting transcripts  127.0.0.1:8752
#   app.macai.agent      the assistant and its tools        127.0.0.1:8753
#   app.macai.claude     only where Claude is chosen        127.0.0.1:8757
# Settings for this Mac live in ~/.config/mac-ai/machine.env; logs in ~/Library/Logs/mac-ai/.
set -euo pipefail
cd "$(dirname "$0")"
REPO=$PWD
CONF=$HOME/.config/mac-ai
ENVF=$CONF/machine.env
OMLX_VERSION=${MACAI_OMLX_VERSION:-0.8.6rc2}   # the version MacAI is tested with
OMLX_SHA256=ad9eff2bc548c1544a285ef6f43e092ce34e21dfced991ef73a1b9eba38a4714   # of that version's wheel
UV_VERSION=0.11.16                             # the installer for it is fetched by version, not "latest"

RECONFIGURE= ; YES= ; MODEL_CHOICE= ; NO_START= ; CLAUDE_CHOICE= ; CLAUDE_VIA=
while (( $# )); do
  a=$1; shift
  case $a in
    --reconfigure) RECONFIGURE=1 ;;
    --yes|-y) YES=1 ;;
    --model) MODEL_CHOICE=${1:-}; shift || true ;;
    --claude) CLAUDE_CHOICE=${1:-}; shift || true ;;
    --claude-via) CLAUDE_VIA=${1:-}; shift || true ;;
    --no-start) NO_START=1 ;;
    --now) export MACAI_NOW=1 ;;
    -h|--help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) print -u2 "unknown option: $a"; exit 2 ;;
  esac
done

# Updating restarts MacAI. In the middle of a call that would split the meeting, so it waits for a better moment.
if [[ -z ${MACAI_NOW:-} && -z $NO_START ]] && curl -s -m 2 http://127.0.0.1:8752/status 2>/dev/null | /usr/bin/python3 -c '
import json, sys
try:
    sys.exit(0 if json.load(sys.stdin).get("live") else 1)
except Exception:
    sys.exit(1)'; then
  print -u2 "MacAI is recording a call right now. Updating would restart it and split the meeting in two."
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
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || die "MacAI needs a Mac with Apple silicon (M1 or later)."
OS_MAJOR=$(sw_vers -productVersion | cut -d. -f1)
(( OS_MAJOR >= 15 )) || die "MacAI needs macOS 15 or later (this is $(sw_vers -productVersion))."
if ! xcode-select -p >/dev/null 2>&1 || ! command -v swiftc >/dev/null 2>&1; then
  xcode-select --install >/dev/null 2>&1 || true
  die "Apple's command line tools are needed to build the app. A window to install them has opened; run ./install.sh again when it has finished."
fi
RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
mkdir -p "$CONF" "$HOME/Library/Logs/mac-ai"
chmod 700 "$CONF" "$HOME/Library/Logs/mac-ai"   # settings, keys and logs of what you asked: for your account only

# ------------------------------------------------------------------ settings for this Mac
if [[ ! -f $ENVF || -n $RECONFIGURE ]]; then
  DATA="$HOME/Library/Application Support/MacAI"
  say "This Mac has $RAM_GB GB of memory. Which model should MacAI use?"
  print "  1) Qwen4 35B on this Mac    best and fully private; wants 48 GB of memory or more; 31 GB download"
  print "  2) Qwen3.5 9B on this Mac   fully private; wants 16 GB or more; 6 GB download; much less able:"
  print "                              fine for moving around and simple questions, unreliable beyond that"
  print "  3) A model in the cloud     works on any Mac: Claude, or any OpenAI-compatible service, with your own key."
  print "                              Your questions, what is on your screen when you ask, what MacAI looks up"
  print "                              to answer (notes, GitHub) and the text of your meetings go to that service."
  if (( RAM_GB >= 48 )); then rec=1; elif (( RAM_GB >= 24 )); then rec=2; else rec=3; fi
  if [[ -n $MODEL_CHOICE ]]; then choice=$MODEL_CHOICE; else ask "Choice (1, 2 or 3)" $rec; choice=$REPLY; fi
  put() { print -r -- "$1=\"$2\"" >> $ENVF; }   # quoted: the folder names have spaces in them
  ask_claude() {  # how Claude is paid for, which Claude model, and the key if one is needed -> $claude_model
    local pick=$CLAUDE_CHOICE key= via=$CLAUDE_VIA code=${MACAI_CLAUDE_CODE_BIN:-$(command -v claude || true)}
    [[ -z $code && -x $HOME/.local/bin/claude ]] && code=$HOME/.local/bin/claude
    if [[ -z $via && -z $CLAUDE_CHOICE ]]; then
      print "  a) Your Claude subscription (Pro or Max), through Claude Code. Nothing is billed by use; it counts"
      print "     against your plan's limits. Needs Claude Code installed and signed in on this Mac"
      [[ -n $code ]] && print "     (found: $code)." || print "     (not found here: https://claude.com/claude-code)."
      print "     Anthropic's terms allow ordinary, individual use of Claude Code on a plan; whether this is that is"
      print "     for you to judge."
      print "  b) An Anthropic API key, billed by use."
      if [[ -n $code ]]; then ask "How (a or b)" a; else ask "How (a or b)" b; fi
      [[ $REPLY == a ]] && via=subscription || via=key
    fi
    if [[ $via == subscription ]]; then
      [[ -n $code ]] || warn "Claude Code was not found. Install it, sign in (run: claude, then /login), and run ./install.sh again."
      put MACAI_CLAUDE_VIA subscription
      [[ -n $code ]] && put MACAI_CLAUDE_CODE_BIN "$code"
      [[ -n ${CLAUDE_CONFIG_DIR:-} ]] && put MACAI_CLAUDE_CODE_CONFIG_DIR "$CLAUDE_CONFIG_DIR"   # the sign-in this shell uses
    fi
    if [[ -z $pick ]]; then
      print "  a) Claude Haiku 5.5    fastest and cheapest; did the everyday tasks it was tried on"
      print "  b) Claude Sonnet 5.5   more able; costs more"
      print "  c) Claude Opus 5.5     most able; costs most"
      if [[ $via == subscription ]]; then ask "Claude model (a, b or c)" c; else ask "Claude model (a, b or c)" a; fi
      pick=$REPLY
    fi
    case $pick in
      a|haiku) claude_model=claude-haiku-5-5 ;; b|sonnet) claude_model=claude-sonnet-5-5 ;; c|opus) claude_model=claude-opus-5-5 ;;
      claude-*) claude_model=$pick ;;
      *) rm -f $ENVF; die "choose haiku, sonnet or opus." ;;
    esac
    if [[ $via == subscription ]]; then
      :  # no key: Claude Code holds the sign-in, MacAI never sees it
    elif [[ -s $CONF/anthropic-api-key ]]; then
      print "Using the Anthropic key already in $CONF/anthropic-api-key."
    elif [[ -z $YES && -z $CLAUDE_CHOICE ]]; then
      print -n "Your Anthropic API key (not shown; stored in $CONF/anthropic-api-key, readable only by you): "
      read -rs key || true; print
      if [[ -n $key ]]; then ( umask 077; print -r -- "$key" > $CONF/anthropic-api-key ); chmod 600 $CONF/anthropic-api-key; fi
    fi
    [[ $via == subscription || -s $CONF/anthropic-api-key ]] || warn "no Anthropic key yet: put it in $CONF/anthropic-api-key (one line) and run ./install.sh again."
    put MACAI_CLAUDE_MODEL "$claude_model"
  }
  print "# MacAI's settings for this Mac. Written by install.sh; edit and run ./install.sh to apply." > $ENVF
  put MACAI_HOME "$DATA"
  put HF_HUB_CACHE "$DATA/hf"
  put MACAI_BATCH_ASR_MODEL "$DATA/speech/whisper-large-v3-turbo"
  case $choice in
    1|2)
      if [[ $choice == 1 ]]; then repo=Jundot/Qwen4-35B-A3B-oQ3h-mtp; else repo=mlx-community/Qwen3.5-9B-4bit; fi
      (( choice == 1 && RAM_GB < 48 )) && warn "this model wants more memory than this Mac has; it may be slow or fail to load."
      put MACAI_LLM_HF_REPO "$repo"
      put MACAI_LLM_LOCAL_MODEL "${repo#*/}"
      put MACAI_OMLX_MODEL_DIR "$DATA/models"
      put MACAI_OMLX_CACHE_DIR "$DATA/kv-cache"
      # keep the model in memory where there is room to spare; elsewhere let it go after 15 idle minutes
      if (( RAM_GB >= 64 )); then put MACAI_LLM_IDLE_SECONDS 0; else put MACAI_LLM_IDLE_SECONDS 900; fi
      # Ask MacAI alone can run on Claude, with everything else staying on this Mac's model
      REPLY=n
      if [[ -n $CLAUDE_CHOICE ]]; then
        REPLY=y
      elif [[ -z $MODEL_CHOICE ]]; then
        print
        print "Ask MacAI (the assistant in the notch) can use Claude instead of the model on this Mac. It is much more able"
        print "at long tasks. What you ask, what is on your screen when you ask, and what it looks up to answer (notes,"
        print "past meetings, GitHub) then go to Anthropic. It runs on your Claude subscription or on an API key."
        print "Dictation and meeting notes stay on this Mac either way."
        ask "Use Claude for Ask MacAI? (y or n)" n
      fi
      if [[ $REPLY == [yY]* ]]; then
        ask_claude
        put MACAI_ASSISTANT_LLM_URL "http://127.0.0.1:8757/v1/chat/completions"
      fi ;;
    3)
      if [[ -n $CLAUDE_CHOICE ]]; then
        REPLY=a
      else
        print "  a) Claude (Anthropic)   the cloud model MacAI is tested with"
        print "  b) Ollama Cloud         https://ollama.com/v1"
        print "  c) OpenAI               https://api.openai.com/v1"
        print "  d) OpenRouter           https://openrouter.ai/api/v1"
        print "  e) another OpenAI-compatible address"
        ask "Service (a to e)" a
      fi
      if [[ $REPLY == a ]]; then
        # Claude speaks its own protocol: a small adapter on this Mac (llm/claude_bridge.py) stands in between
        ask_claude
        put MACAI_LLM_CLOUD_URL "http://127.0.0.1:8757/v1"
        put MACAI_LLM_CLOUD_MODEL "$claude_model"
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
        put MACAI_LLM_CLOUD_URL "$url"
        put MACAI_LLM_CLOUD_MODEL "$model"
      fi ;;
    *) rm -f $ENVF; die "choose 1, 2 or 3." ;;
  esac
  chmod 600 $ENVF
  say "Settings written to $ENVF"
fi
set -a; source $ENVF; set +a

# ------------------------------------------------------------------ Python and its packages
# A Python of your own for a service (MACAI_PYTHON, MACAI_LLM_PYTHON, MACAI_OMLX_BIN in machine.env) is left alone.
need_uv=
[[ -z ${MACAI_PYTHON:-} ]] && need_uv=1
[[ -z ${MACAI_LLM_CLOUD_URL:-} && -z ${MACAI_OMLX_BIN:-} ]] && need_uv=1
if [[ -n $need_uv ]] && ! command -v uv >/dev/null 2>&1; then
  export PATH="$HOME/.local/bin:$PATH"
  if ! command -v uv >/dev/null 2>&1; then
    say "Installing uv (it fetches Python and packages; goes to ~/.local/bin)"
    curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | sh
  fi
  command -v uv >/dev/null 2>&1 || die "uv could not be installed. Install it from https://docs.astral.sh/uv/ and run this again."
fi
if [[ -z ${MACAI_PYTHON:-} ]]; then
  if [[ ! -x .venv/bin/python ]]; then say "Setting up Python for the assistant and speech (.venv)"; uv venv --quiet --python 3.12 .venv; fi
  uv pip install --quiet --python .venv/bin/python -r requirements.txt
  PY=$REPO/.venv/bin/python
else
  PY=$MACAI_PYTHON
  [[ -x $PY ]] || die "MACAI_PYTHON in $ENVF points to $PY, which is not there."
fi
if [[ -z ${MACAI_LLM_CLOUD_URL:-} && -z ${MACAI_OMLX_BIN:-} ]]; then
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
if [[ -x "$(dirname $PY)/hf" && -z ${MACAI_SKIP_DOWNLOADS:-} ]]; then
  export HF_HUB_CACHE=${HF_HUB_CACHE:-$HOME/.cache/huggingface/hub}
  say "Speech models (about 2.5 GB the first time)"
  hf download mlx-community/Qwen3-ASR-1.7B-8bit >/dev/null
  hf download mlx-community/silero-vad >/dev/null
  if [[ -n ${MACAI_BATCH_ASR_MODEL:-} && ! -f $MACAI_BATCH_ASR_MODEL/weights.safetensors ]]; then
    # the model that writes up finished meetings: its weights for MLX, plus the original's tokenizer files
    ( hf download mlx-community/whisper-large-v3-turbo --local-dir "$MACAI_BATCH_ASR_MODEL" >/dev/null &&
      hf download openai/whisper-large-v3-turbo added_tokens.json generation_config.json merges.txt normalizer.json \
        preprocessor_config.json special_tokens_map.json tokenizer.json tokenizer_config.json vocab.json \
        --local-dir "$MACAI_BATCH_ASR_MODEL" >/dev/null ) ||
      warn "the meeting-notes speech model could not be fetched; meetings will be written up with the dictation model instead."
  fi
  if [[ -n ${MACAI_LLM_HF_REPO:-} ]]; then
    dest="$MACAI_OMLX_MODEL_DIR/${MACAI_LLM_LOCAL_MODEL}"
    if [[ ! -f $dest/config.json ]] || ! "$PY" -I -c "
import json, sys
from pathlib import Path
d = Path(sys.argv[1])
try:
    files = set(json.loads((d / 'model.safetensors.index.json').read_text())['weight_map'].values())
except (OSError, ValueError, KeyError):
    files = {'model.safetensors'}
sys.exit(0 if all((d / f).exists() for f in files) else 1)" "$dest"; then
      say "Downloading the model $MACAI_LLM_HF_REPO (large; it resumes if interrupted)"
      mkdir -p "$dest"
      hf download "$MACAI_LLM_HF_REPO" --local-dir "$dest"
    fi
  fi
fi

# ------------------------------------------------------------------ the app and the services
if [[ -n $NO_START ]]; then say "Prepared. Run ./install.sh to build the app and start it."; exit 0; fi
say "Building MacAI.app"
app/build.sh
say "Starting the services"
U=gui/$(id -u)
for svc in $(/usr/bin/python3 scripts/services.py labels); do launchctl bootout $U/$svc 2>/dev/null || true; done
for svc in $(/usr/bin/python3 scripts/services.py labels); do  # stopping takes a moment (a model has to let go of its memory)
  for i in {1..80}; do launchctl print $U/$svc >/dev/null 2>&1 || break; sleep 0.5; done
done
for svc in $(/usr/bin/python3 scripts/services.py write); do
  ok=
  for try in 1 2 3 4 5; do
    launchctl bootstrap $U ~/Library/LaunchAgents/$svc.plist 2>/dev/null && { ok=1; break; }
    launchctl print $U/$svc >/dev/null 2>&1 && { ok=1; break; }  # it is loaded already
    sleep 2
  done
  [[ -n $ok ]] || warn "could not start $svc; see ~/Library/Logs/mac-ai/ and try: launchctl bootstrap $U ~/Library/LaunchAgents/$svc.plist"
done

print
say "MacAI is installed. Look for its icon in the menu bar."
cat <<'EOF'

The first time, macOS asks for these. MacAI cannot work without them:
  Microphone                    dictation and meeting notes
  Accessibility                 the dictation key, and clicking and typing for you
  Screen & System Audio Recording   seeing your screen when you ask; the other side of calls
  "MacAI wants to control ..."  asked once per app, the first time it works in that app
Settings are in the menu bar icon > Settings. Who you are (so answers fit you): ~/.config/mac-ai/copilot-context.md

Try it: double-tap Right Option and type a question, or hold Right Option and speak to dictate.
Logs: ~/Library/Logs/mac-ai/     Remove everything: ./uninstall.sh
EOF
