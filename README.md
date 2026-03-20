# Linux Notification Client

Python service for Linux Mint that:

- polls a remote notification server,
- shows desktop notifications through `notify-send`,
- runs topic-specific commands when a new message arrives,
- provides a local web UI for configuration and restart.

## Features

- JWT authentication support
- Topic list sync from `/api/topics`
- Special handling for `general` topic through `/api/messages`
- Per-topic command execution, for example:
  - `mpg123 /opt/sounds/fire-alarm.mp3`
  - `aplay /opt/sounds/security.wav`
- JSON-based configuration storage
- Ready-to-adapt `systemd` service file

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 main.py
```

Open:

```text
http://127.0.0.1:5000
```

## Quick systemd install

```bash
./scripts/install_user_service.sh
```

This script:

- creates `.venv` if needed,
- installs Python dependencies,
- warns if `notify-send` or `mpg123` are missing,
- installs `systemd --user` unit,
- enables and starts the service.

## Example Topic Commands

Fire alarm:

```bash
mpg123 /opt/sounds/fire-alarm.mp3
```

Security alarm:

```bash
mpg123 /opt/sounds/security-alarm.mp3
```

Each command receives these environment variables:

- `NOTIFY_TOPIC`
- `NOTIFY_MESSAGE_ID`
- `NOTIFY_MESSAGE_CONTENT`
- `NOTIFY_MESSAGE_CREATED_AT`
- `NOTIFY_MESSAGE_SENDER_ID`

## systemd

Copy and adapt:

```bash
deploy/linux-notification-client.service
```

Typical install flow:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/linux-notification-client.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now linux-notification-client.service
```

Then manage it with:

```bash
systemctl --user status linux-notification-client.service
systemctl --user restart linux-notification-client.service
```

## Tests

Run tests from the virtual environment:

```bash
./.venv/bin/python -m unittest discover -s tests -v
```
