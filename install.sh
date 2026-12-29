#!/usr/bin/env bash
# Builds and starts MusicGrabber. Safe to run again: your answers and data are kept.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
stop() { echo; echo "STOPPED: $*" >&2; exit 1; }

command -v docker >/dev/null || stop "Docker isn't installed. See https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || stop "Docker Compose is missing. Install the docker-compose-plugin package."
docker info >/dev/null 2>&1 || stop "Can't reach Docker. Start it, or run this with: sudo bash install.sh"

there=$(docker ps -aq --filter 'name=^/music-grabber$')
if [ -n "$there" ]; then
  from=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$there")
  [ "$from" = musicgrabber-custom ] || stop "You already have a container named music-grabber. Nothing was changed. To switch it over and keep its data, see "Already running MusicGrabber" in README.md."
  dir=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$there")
  [ "$dir" = "$PWD" ] || stop "MusicGrabber is already installed in $dir. Nothing was changed. Update it there, see README.md."
fi

if [ ! -f .env ]; then
  uid=${SUDO_UID:-$(id -u)}; gid=${SUDO_GID:-$(id -g)}
  [ "$uid" != 0 ] || stop "Run this as your normal user (sudo from that user is fine), so your music isn't owned by root."
  read -rp "Full path to your music folder: " music
  music=${music%/}
  case $music in /*) ;; *) stop "That has to be a full path, like /mnt/music" ;; esac
  case $music in *\'*) stop "The path can't contain an apostrophe." ;; esac
  [ -d "$music" ] || stop "$music doesn't exist. If it's on another drive, check that it's mounted."
  if [ "$(id -u)" = 0 ]; then can=(sudo -u "#$uid" test -w "$music"); else can=(test -w "$music"); fi
  "${can[@]}" || stop "Your user can't write to $music. Fix its permissions first."
  read -rp "Port for the website [38274]: " port
  port=${port:-38274}
  [[ $port =~ ^[0-9]+$ ]] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || stop "$port isn't a port number."
  mkdir -p data; [ "$(id -u)" != 0 ] || chown "$uid:$gid" data
  printf "MUSIC='%s'\nPORT=%s\nPUID=%s\nPGID=%s\n" "$music" "$port" "$uid" "$gid" > .env
  echo "Saved your answers in $(pwd)/.env"
fi

echo; echo "Building. The first time downloads about 1 GB or more..."
docker compose build || stop "The build failed, see above. MusicGrabber was not started or changed."
docker compose up -d || stop "It didn't start, see above. If the port is taken, change PORT in .env and run this again."

echo "Waiting for it to come up..."
up=
for _ in $(seq 60); do
  if docker exec music-grabber python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/', timeout=3)" >/dev/null 2>&1; then up=1; break; fi
  sleep 2
done
[ -n "$up" ] || { docker compose logs --tail 30; stop "It isn't answering after two minutes. The last log lines are above."; }

for f in $(cd image && find . -type f ! -name Dockerfile | sed 's|^\./||'); do
  docker exec -i music-grabber cmp -s - "/opt/musicgrabber/$f" < "image/$f" || stop "$f in the container isn't the custom version."
done
port=$(sed -n 's/^PORT=//p' .env)
ip=$(hostname -I 2>/dev/null | awk '{print $1}') || true
echo; echo "INSTALLED, with all the custom parts in place."
echo "Open http://${ip:-localhost}:$port"
