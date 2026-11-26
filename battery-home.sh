#!/bin/zsh
# One short tick owns both charging and discharge. No background worker can restore an obsolete limit.
# AlDente does both: the URL scheme sets the limit, its Discharge button drains to that limit.
set -eu
CONFIG="$HOME/.config/battery-home/config"
HOME_GATEWAY=""
HOME_LIMIT=50
HOME_DRIFT=10
AWAY_LIMIT=100
COMMUTE_MINUTES=55
CHARGE_LEAD_MINUTES=180
OUTING_EXCLUDE_REGEX=""
[[ -f "$CONFIG" ]] && source "$CONFIG"
[[ -z "$HOME_GATEWAY" ]] && exit 0
BASE="$HOME/.config/battery-home"
STATE="$HOME/.battery-home-state"
ALDENTE_ID="com.apphousekitchen.aldente-pro"
CAFFEINATE="${CAFFEINATE_CLI:-/usr/bin/caffeinate}"
DEFAULTS="${DEFAULTS_CLI:-/usr/bin/defaults}"
SET_LIMIT_FILE="$BASE/set-limit"
prev=$(cat "$STATE" 2>/dev/null || true)

set_limit() {
  open -g -b "$ALDENTE_ID"
  sleep 3
  open -g "aldente://limit/$1"
  print -r -- "$1" > "$SET_LIMIT_FILE"
}

# Discharge by cutting the adapter through the SMC CHIE key (08 = adapter off, 00 = on).
# battery CLI's key detection fails on macOS 27 and AlDente's button is a toggle, but the
# raw key works through the sudoers entry battery CLI installed.
SMC="${SMC_CLI:-/usr/local/co.palokaj.battery/smc}"
SUDO="${SUDO_CLI-sudo -n}"
adapter() {
  if [[ "$1" == off ]]; then ${=SUDO} "$SMC" -k CHIE -w 08; else ${=SUDO} "$SMC" -k CHIE -w 00; fi
}
# AlDente rewrites the charge state on every 1% step below 80%, which resets CHIE to 00 and puts the
# adapter back for up to a tick. With AlDente quit the key stays at 08, so the drain runs without it
# and it comes back (restoring its saved limit) just before the adapter does.
quit_aldente() {
  osascript -e "if application id \"$ALDENTE_ID\" is running then tell application id \"$ALDENTE_ID\" to quit" >/dev/null 2>&1 || true
}
start_discharge() {
  set_limit "$HOME_LIMIT"
  sleep 2
  quit_aldente
  adapter off
}
stop_discharge() {
  open -g -b "$ALDENTE_ID"
  sleep 3
  adapter on
}

# A discharge the user started in AlDente (adapter attached, battery draining, and the CHIE key not
# cut by this script) is a manual hold too: the script neither raises the limit nor restores power.
# AlDente on macOS 27 discharges through the native MCL limit, so CHIE stays 00 while it runs.
manual_discharge() {
  local batt
  batt=$(pmset -g batt 2>/dev/null || true)
  [[ "$batt" == *"AC attached"* && "$batt" == *discharging* ]] || return 1
  [[ "$(${=SUDO} "$SMC" -k CHIE -r 2>/dev/null || true)" != *"bytes 08"* ]]
}

# A limit the user set by hand (AlDente's chargeVal differs from the last value this script wrote)
# is a manual hold: the script never raises it. The hold ends when the script next writes a limit
# that matches it (arriving home sets HOME_LIMIT) or when the user sets the last written value back.
manual_hold() {
  local wanted current
  wanted=$(cat "$SET_LIMIT_FILE" 2>/dev/null || true)
  [[ -z "$wanted" ]] && return 1
  current=$("$DEFAULTS" read "$ALDENTE_ID" chargeVal 2>/dev/null || true)
  [[ -n "$current" && "$current" != "$wanted" ]]
}

gw=$(ipconfig getoption en0 router 2>/dev/null || true)
if [[ -z "$gw" ]]; then
  if [[ "$prev" == "home-discharge" ]]; then
    stop_discharge
    print -r -- home > "$STATE"
  fi
  exit 0
fi
location="away"
[[ "$gw" == "$HOME_GATEWAY" ]] && location="home"
day=$(TZ=Asia/Seoul date +%F)
completed=$(cat "$BASE/completed-day" 2>/dev/null || true)
if [[ "$location" == "away" ]]; then
  print -r -- "$day" > "$BASE/completed-day"
  mode="away"
else
  mode="home"
  if [[ -f "$BASE/calendar-url" ]]; then
    mode=$("$BASE/venv/bin/python" "$HOME/bin/calendar-plan.py" --mode --commute "$COMMUTE_MINUTES" --lead "$CHARGE_LEAD_MINUTES" --completed-date "$completed" --exclude "$OUTING_EXCLUDE_REGEX" || true)
    if [[ "$mode" == "unknown" || -z "$mode" ]]; then
      if [[ "$prev" == "home-discharge" ]]; then
        stop_discharge
        print -r -- home > "$STATE"
      fi
      exit 1
    fi
  fi
fi
pct=$(pmset -g batt | /usr/bin/grep -Eo '[0-9]+%' | head -1 | tr -d '%')
# Full in the charge window: the rest of the window is home mode, so the battery drains back to the
# home limit with the adapter cut instead of sitting at 100% (a lower AlDente limit alone only stops charging).
FULL_DAY_FILE="$BASE/full-day"
if [[ "$mode" == "prepare" ]]; then
  if [[ "$(cat "$FULL_DAY_FILE" 2>/dev/null || true)" == "$day" ]]; then
    mode="home"
  elif [[ "$prev" == "prepare" && -n "$pct" && "$pct" -ge "$AWAY_LIMIT" && "$(cat "$SET_LIMIT_FILE" 2>/dev/null || true)" == "$AWAY_LIMIT" ]]; then
    print -r -- "$day" > "$FULL_DAY_FILE"
    print -r -- "$(date -Iseconds) charged to $pct%, draining to $HOME_LIMIT"
    mode="home"
  fi
fi
if [[ "$mode" == "prepare" || "$mode" == "away" ]]; then
  if [[ "$prev" != "$mode" ]]; then
    if manual_discharge; then
      print -r -- "$(date -Iseconds) manual discharge kept, not charging"
    elif manual_hold; then
      [[ "$prev" == "home-discharge" ]] && stop_discharge
      print -r -- "$(date -Iseconds) manual limit kept, not raising to $AWAY_LIMIT"
    else
      [[ "$prev" == "home-discharge" ]] && stop_discharge
      set_limit "$AWAY_LIMIT"
      if [[ "$mode" == "prepare" ]]; then
        "$CAFFEINATE" -s -t "$(( CHARGE_LEAD_MINUTES * 60 ))" >/dev/null 2>&1 &!
      fi
    fi
  fi
elif [[ "$prev" == "home-discharge" ]]; then
  if manual_hold; then
    # The user raised the limit in AlDente to charge on purpose: stop the drain and leave it alone.
    stop_discharge
    print -r -- "$(date -Iseconds) manual limit set during drain, charging allowed"
  elif [[ -z "$pct" || "$pct" -gt "$HOME_LIMIT" ]]; then
    mode="home-discharge"
    # The adapter is back while the drain is unfinished: AlDente is running again (relaunched by the
    # user or at login) and reset the key. Quit it and cut again.
    if [[ "$(${=SUDO} "$SMC" -k CHIE -r 2>/dev/null || true)" != *"bytes 08"* ]]; then
      quit_aldente
      adapter off
      print -r -- "$(date -Iseconds) adapter came back at $pct%, cut again"
    fi
  else
    stop_discharge
  fi
elif [[ "$prev" != "home" ]]; then
  # Any arrival at home mode (return from outside or end of a charge window) drains to the home limit.
  if [[ -n "$pct" && "$pct" -gt "$HOME_LIMIT" ]]; then
    start_discharge
    mode="home-discharge"
  else
    set_limit "$HOME_LIMIT"
  fi
elif [[ -n "$pct" && "$pct" -ge $(( HOME_LIMIT + HOME_DRIFT )) ]] && ! manual_hold && ! manual_discharge \
    && [[ "$(pmset -g batt 2>/dev/null)" == *"AC attached"* ]]; then
  # Already home but well above the home limit: the Mac charged while shut down or booting, before
  # AlDente was running to stop it, and a lower limit alone never brings it back down. Drain again.
  print -r -- "$(date -Iseconds) charged to $pct% while home, draining to $HOME_LIMIT"
  start_discharge
  mode="home-discharge"
fi
if [[ "$prev" != "$mode" ]]; then
  print -r -- "$(date -Iseconds) $prev -> $mode battery=$pct"
fi
print -r -- "$mode" > "$STATE"
