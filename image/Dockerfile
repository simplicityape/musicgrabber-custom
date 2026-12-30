# The official v4.8.1 image plus the files changed in this fork.
FROM g33kphr33k/musicgrabber@sha256:5831dd4772bf454e4fc5ebbd6febe086ea47dde28912e7c78d7edf16b1a44e20
# File a song straight into its album folder, not Singles first
ENV AUTO_ALBUM_SINGLES=true
COPY routes/jobs.py /opt/musicgrabber/routes/jobs.py
COPY downloads/finish.py /opt/musicgrabber/downloads/finish.py
COPY real_album.py /opt/musicgrabber/real_album.py
COPY core/db.py /opt/musicgrabber/core/db.py
COPY interrupted.py /opt/musicgrabber/interrupted.py
COPY ingest/playlist_reads.py /opt/musicgrabber/ingest/playlist_reads.py
COPY routes/bulk.py /opt/musicgrabber/routes/bulk.py
COPY static/js/bulk.js /opt/musicgrabber/static/js/bulk.js
COPY ingest/missing_retry.py /opt/musicgrabber/ingest/missing_retry.py
COPY app.py /opt/musicgrabber/app.py
COPY library/upgrades.py /opt/musicgrabber/library/upgrades.py
COPY library/single_upgrades.py /opt/musicgrabber/library/single_upgrades.py
COPY library/plex_playlists.py /opt/musicgrabber/library/plex_playlists.py
COPY core/settings.py /opt/musicgrabber/core/settings.py
COPY core/models.py /opt/musicgrabber/core/models.py
COPY static/js/settings.js /opt/musicgrabber/static/js/settings.js
COPY static/index.html /opt/musicgrabber/static/index.html
COPY downloads/plex_new_playlists.py /opt/musicgrabber/downloads/plex_new_playlists.py
COPY downloads/m3u.py /opt/musicgrabber/downloads/m3u.py
