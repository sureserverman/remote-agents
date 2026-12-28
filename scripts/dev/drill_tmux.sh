#!/usr/bin/env bash
# Run a command against a private tmux server that cannot outlive it.
#
#   scripts/dev/drill_tmux.sh NAME COMMAND [ARGUMENT...]
#
# The server is `ra-drill-<this script's pid>-NAME`. COMMAND finds that in $RA_DRILL_SOCKET, with
# one session, `drill`, already in it:
#
#   scripts/dev/drill_tmux.sh limits bash -c 'tmux -L "$RA_DRILL_SOCKET" send-keys -t drill date Enter'
#
# When COMMAND ends, fails, or this script is stopped or killed, the server and its socket are
# removed. Where there is no `setsid` (macOS), an outright kill of the whole process group is the
# one end that leaves them. What the panes started and detached is not followed.
#
# remote-agents itself, started in the drill, does not act on this server. It acts on
# `-L remote-agents`, the owner's, with the database of its HOME. Give such a drill a scratch HOME
# and a scratch TMUX_TMPDIR, both: with one of them it pairs the owner's sessions with an empty
# database, or their database with an empty server. The sessions it starts are then on
# "$TMUX_TMPDIR/tmux-<uid>/remote-agents", which the drill ends itself.
#
# TMUX and REMOTE_AGENTS_SESSION_ID are cleared: started from a managed pane, a drill would
# otherwise speak for that pane's session on the owner's console.
# shellcheck disable=SC2329  # the functions run from traps and in the watcher
set -uo pipefail

name=${1-}
if [[ $# -lt 2 || ! $name =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]]; then
  echo "usage: ${0##*/} NAME COMMAND [ARGUMENT...]   (NAME: letters, digits, . _ -)" >&2
  exit 2
fi
shift
unset TMUX TMUX_PANE REMOTE_AGENTS_SESSION_ID RA_DRILL_SOCKET

socket="ra-drill-$$-$name"
socket_path="${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)/$socket"
command_pid=

# Asked first and then made to: a command still running could open the server again. Five seconds
# are for a drill's own cleanup.
end_process() {
  local tries
  kill "$1" 2>/dev/null || return
  for ((tries = 0; tries < 50; tries++)); do
    sleep 0.1
    kill -0 "$1" 2>/dev/null || return
  done
  kill -KILL "$1" 2>/dev/null
}

# The server ends by its pid: the tmux command for it is one no file here may hold
# (tests/security/check_surface.py).
remove_server() {
  local server terminal program programs="" ending=()
  # All that is attached to a pane's terminal, for what was typed into its shell too. A dead pane
  # kept on screen still names its old terminal, which may be another program's by now.
  for terminal in $(tmux -L "$socket" list-panes -a -F '#{?pane_dead,,#{pane_tty}}' 2>/dev/null); do
    programs+=" $(ps -o pid= -t "$terminal")"
  done
  server=$(tmux -L "$socket" display-message -p '#{pid}' 2>/dev/null)
  [[ $server =~ ^[1-9][0-9]*$ ]] && end_process "$server"
  # The closing tells each of them to end, which a program may ignore.
  for program in $programs; do
    end_process "$program" &
    ending+=($!)
  done
  for program in ${ending[@]+"${ending[@]}"}; do wait "$program"; done
  rm -f -- "$socket_path"
}

# The watcher reads until this script is gone, which a SIGKILL cannot prevent: the pipe closes.
# In a session of its own, a kill of the whole group misses it. It is told the command's pid, and
# `finished` once there is nothing left to stop.
watch_script() {
  local line last=
  trap '' HUP INT TERM
  while IFS= read -r line; do last=$line; done
  [[ $last == finished ]] && return
  [[ $last =~ ^[1-9][0-9]*$ ]] && end_process "$last"
  remove_server
}
own_session=$(command -v setsid || true)
exec 9> >(
  export socket socket_path
  export -f watch_script end_process remove_server
  exec ${own_session:+"$own_session"} bash -c watch_script >/dev/null 2>&1
)

finish() {
  trap '' HUP INT TERM
  local pids=${command_pid:-}
  if [[ -z $pids ]]; then
    pids=$(jobs -p 2>/dev/null)
  fi
  for pid in $pids; do
    end_process "$pid"
  done
  remove_server
  echo finished >&9
}
trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Not before the watcher has started: with this in its environment the reaper would take it, at
# work after a kill, for something the drill left.
export RA_DRILL_SOCKET=$socket
tmux -L "$socket" -f /dev/null new-session -d -s drill -x 200 -y 50 9>&- || exit 1
# A background command starts deaf to an interrupt, with everything below it, unless told not to.
# Not with `trap`: macOS's bash 3.2 cannot undo there what it was started with.
# shellcheck disable=SC2016  # perl's own variables
hearing='$SIG{INT} = $SIG{QUIT} = "DEFAULT"; exec {$ARGV[0]} @ARGV or print STDERR "$ARGV[0]: $!\n"; exit 127'
(exec perl -e "$hearing" -- "$@") <&0 9>&- &
command_pid=$!
echo "$command_pid" >&9
wait "$command_pid"
status=$?
command_pid=
exit "$status"
