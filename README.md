# MusicGrabber, custom version

MusicGrabber 4.8.1 with a few extras:

- Each new song is matched to its real album and gets that album's cover.
- Songs go straight into their album folder: `Albums/Artist/Album` in your music folder.
- Songs cut off by a restart are tried again.
- Big playlists are read in the background, and the song lists are saved to load again or download as text.
- An admin account sees everyone's downloads.

## You need

- A Linux machine with Docker and Docker Compose. A regular Intel or AMD one is the safe choice. ARM, like a Raspberry Pi, is untested.
- A music folder your user can write to.

**Already running MusicGrabber?** Skip the install and go to the next section.

## Already running MusicGrabber

This works for the official version and for the zip version. Your settings, accounts and data stay.

1. Copy your `data` folder somewhere safe while MusicGrabber is stopped.
2. If you run the official version, check that it isn't newer than 4.8.1. Going back to an older version could break its database.
3. In your compose file, find the `image:` line under `music-grabber`, and the `build:` and `pull_policy:` lines if you have them. Replace them with these two:

```yaml
    build: https://github.com/simplicityape/musicgrabber-custom.git#main:image
    image: musicgrabber-custom:local
```

4. In that folder, run:

```bash
docker compose up -d --build
```

**To update later**, run that same command again. It gets the newest version from here. Turn off anything that updates containers for you, like Watchtower, for this one.

## Install

```bash
git clone https://github.com/simplicityape/musicgrabber-custom.git
cd musicgrabber-custom
bash install.sh
```

It asks for your music folder and a port, then builds and starts everything. At the end it prints the address to open.

**There is no login at first.** Anyone who can open the page can use it. Keep it on your home network, and don't forward its port on your router. Adding a second account in Settings turns on logins.

## Try it

Grab one song that you know is on an album. Check that it lands in the right album folder with the right cover.

To watch what it decides:

```bash
docker compose logs -f | grep -E "Real album|Album cover"
```

## Turn on the nightly retry

Songs a bulk import couldn't get can be looked for again at night, about 1, 2, 4, 7 and 14 nights later. It's off until you add this under `environment:` in your compose file:

```yaml
      RETRY_MISSING: "true"
```

If your lines there start with a dash, write it as `- RETRY_MISSING=true`. Then run `docker compose up -d`.

It starts at 2 AM by the container's clock, or at 8 AM if that clock is on UTC, which is 2 or 3 AM US Central. To pick the hour yourself, add `RETRY_MISSING_HOUR: "4"`. Albums, watched playlists and watched artists aren't included, because MusicGrabber has its own ways to fill those.

## Make your playlists in Plex too

When a bulk import with a playlist finishes, MusicGrabber can make that playlist in Plex, with the same name and song order. It's off until you turn it on:

1. In MusicGrabber's Settings, fill in your Plex address and token.
2. Add this under `environment:` in your compose file, then run `docker compose up -d`:

```yaml
      PLEX_PLAYLISTS: "true"
```

If your lines there start with a dash, write it as `- PLEX_PLAYLISTS=true`.

Then import a playlist with **Create M3U playlist from these songs** ticked. The Plex playlist appears once the import is done and Plex has found the new songs.

- Plex has to use the same music folder that MusicGrabber saves to.
- Songs you already had are included. Songs it couldn't get are left out. With the nightly retry on, they're added when it finds them.
- Importing a playlist again under the same name adds the new songs to the one you have. It never removes songs, and a song you took out in Plex stays out.
- The playlist shows up for the Plex account the token belongs to.
- Only bulk imports do this, not watched playlists.

To see what it did: `docker compose logs | grep "Plex playlist"`

## Good to know

- Only new downloads get fixed. Music you already have isn't touched.
- A song only joins an album you already have if that album is in `Albums/Artist/Album`. Otherwise it gets a new folder there.
- Songs that only came out as singles stay in the singles folder.
- Albums by Ye are filed under Kanye West, and Young Jeezy under Jeezy. To change that, edit the `SAME = ` line in `image/real_album.py` and run `bash install.sh` again.
- Album and cover lookups use Deezer and MusicBrainz, with no account or key.

## Later

Run these in this folder.

| To | Do this |
|---|---|
| Stop it | `docker compose down` |
| Start it | `docker compose up -d` |
| Change the folder or port | Edit `.env`, then `bash install.sh` |
| Get a newer version | `git pull && bash install.sh` |
| Back it up | Stop it, then copy `.env` and `data` |

It does not update itself. Don't swap in the official `latest` image, because that drops the extras.

MusicGrabber is made by g33kphr33k: https://gitlab.com/g33kphr33k/musicgrabber
