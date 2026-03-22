import json
import os
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from flask import Flask, redirect, render_template, request, url_for


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"


@dataclass
class TopicConfig:
    enabled: bool = False
    command: str = ""


@dataclass
class AppConfig:
    server_url: str = "http://localhost:8080"
    jwt_token: str = ""
    poll_interval_seconds: int = 10
    notify_title_prefix: str = "Notification"
    default_notification_command: str = "notify-send"
    topics: dict[str, TopicConfig] = field(default_factory=dict)


class ConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self._ensure_exists()

    def _ensure_exists(self) -> None:
        with self.lock:
            if self.path.exists():
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(asdict(AppConfig()), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    def load(self) -> AppConfig:
        self._ensure_exists()
        with self.lock:
            raw = json.loads(self.path.read_text(encoding="utf-8"))

        topics = {
            name: TopicConfig(
                enabled=bool(values.get("enabled", False)),
                command=str(values.get("command", "")),
            )
            for name, values in raw.get("topics", {}).items()
        }

        return AppConfig(
            server_url=str(raw.get("server_url", "http://localhost:8080")).rstrip("/"),
            jwt_token=str(raw.get("jwt_token", "")),
            poll_interval_seconds=max(2, int(raw.get("poll_interval_seconds", 10))),
            notify_title_prefix=str(raw.get("notify_title_prefix", "Notification")),
            default_notification_command=str(
                raw.get("default_notification_command", "notify-send")
            ),
            topics=topics,
        )

    def save(self, config: AppConfig) -> None:
        payload = asdict(config)
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )


class NotificationClient:
    def __init__(self, config_store: ConfigStore) -> None:
        self.config_store = config_store
        self.stop_event = threading.Event()
        self.reload_event = threading.Event()
        self.state_lock = threading.Lock()
        self.available_topics: list[str] = []
        self.last_status = "Idle"
        self.last_error = ""
        self.last_poll_at = ""
        self.seen_message_ids: set[str] = set()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def restart(self) -> None:
        self.reload_event.set()

    def stop(self) -> None:
        self.stop_event.set()
        self.reload_event.set()
        self.thread.join(timeout=5)

    def get_state(self) -> dict[str, Any]:
        with self.state_lock:
            return {
                "available_topics": list(self.available_topics),
                "last_status": self.last_status,
                "last_error": self.last_error,
                "last_poll_at": self.last_poll_at,
            }

    def fetch_topics_now(self) -> tuple[list[str], str]:
        try:
            config = self.config_store.load()
            topics = self._fetch_topics(config)
            self._set_status("Fetched topics successfully", "")
            return topics, ""
        except Exception as exc:  # noqa: BLE001
            error_message = str(exc)
            self._set_status("Failed to fetch topics", error_message)
            return [], error_message

    def _run_loop(self) -> None:
        while not self.stop_event.is_set():
            config = self.config_store.load()
            try:
                topics = self._fetch_topics(config)
                self._poll_enabled_topics(config, topics)
                self._set_status("Polling successful", "")
            except Exception as exc:  # noqa: BLE001
                self._set_status("Polling failed", str(exc))

            wait_seconds = config.poll_interval_seconds
            self.reload_event.wait(timeout=wait_seconds)
            self.reload_event.clear()

    def _set_status(self, status: str, error: str) -> None:
        with self.state_lock:
            self.last_status = status
            self.last_error = error
            self.last_poll_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _fetch_topics(self, config: AppConfig) -> list[str]:
        response = requests.get(
            f"{config.server_url}/api/topics",
            headers=self._headers(config),
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
        topics = payload.get("topics", [])

        if not isinstance(topics, list):
            raise ValueError("Invalid /api/topics response format")

        cleaned_topics = sorted(str(topic) for topic in topics)
        with self.state_lock:
            self.available_topics = cleaned_topics
        return cleaned_topics

    def _poll_enabled_topics(self, config: AppConfig, available_topics: list[str]) -> None:
        enabled_topics = [
            topic_name
            for topic_name, topic_config in config.topics.items()
            if topic_config.enabled
        ]

        for topic_name in enabled_topics:
            if topic_name != "general" and topic_name not in available_topics:
                continue

            messages = self._fetch_messages(config, topic_name)
            for message in messages:
                if self._is_duplicate(topic_name, message):
                    continue

                self._show_notification(config, topic_name, message)
                self._run_topic_command(config, topic_name, message)

    def _fetch_messages(self, config: AppConfig, topic_name: str) -> list[dict[str, Any]]:
        if topic_name == "general":
            endpoint = f"{config.server_url}/api/messages"
        else:
            endpoint = f"{config.server_url}/api/messages/{topic_name}"

        response = requests.get(endpoint, headers=self._headers(config), timeout=15)
        response.raise_for_status()
        payload = response.json()
        messages = payload.get("messages", [])

        if not isinstance(messages, list):
            raise ValueError(f"Invalid messages response for topic '{topic_name}'")

        return [message for message in messages if isinstance(message, dict)]

    def _show_notification(
        self, config: AppConfig, topic_name: str, message: dict[str, Any]
    ) -> None:
        title = f"{config.notify_title_prefix}: {topic_name}"
        content = str(message.get("content", ""))

        subprocess.run(
            [*shlex.split(config.default_notification_command), title, content],
            check=False,
        )

    def _run_topic_command(
        self, config: AppConfig, topic_name: str, message: dict[str, Any]
    ) -> None:
        topic_config = config.topics.get(topic_name)
        if not topic_config or not topic_config.command.strip():
            return

        env = os.environ.copy()
        env["NOTIFY_TOPIC"] = topic_name
        env["NOTIFY_MESSAGE_ID"] = str(message.get("id", ""))
        env["NOTIFY_MESSAGE_CONTENT"] = str(message.get("content", ""))
        env["NOTIFY_MESSAGE_CREATED_AT"] = str(message.get("created_at", ""))
        env["NOTIFY_MESSAGE_SENDER_ID"] = str(message.get("sender_id", ""))

        subprocess.Popen(  # noqa: S603
            shlex.split(topic_config.command),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _is_duplicate(self, topic_name: str, message: dict[str, Any]) -> bool:
        message_id = message.get("id")
        dedupe_key = f"{topic_name}:{message_id}"

        if message_id is None:
            return False

        if dedupe_key in self.seen_message_ids:
            return True

        self.seen_message_ids.add(dedupe_key)
        return False

    @staticmethod
    def _headers(config: AppConfig) -> dict[str, str]:
        headers = {"accept": "application/json"}
        if config.jwt_token.strip():
            headers["authorization"] = f"Bearer {config.jwt_token.strip()}"
        return headers


def _build_topics_config(
    form_topics: list[str], current_topics: dict[str, TopicConfig], form: Any
) -> dict[str, TopicConfig]:
    topics: dict[str, TopicConfig] = {}
    for topic_name in form_topics:
        normalized_name = topic_name.strip()
        if not normalized_name:
            continue

        existing = current_topics.get(normalized_name, TopicConfig())
        enabled = form.get(f"enabled::{normalized_name}") == "on"
        command = form.get(f"command::{normalized_name}", existing.command).strip()
        topics[normalized_name] = TopicConfig(enabled=enabled, command=command)

    return dict(sorted(topics.items()))


def create_app(config_path: Path = CONFIG_PATH) -> Flask:
    app = Flask(__name__)
    config_store = ConfigStore(config_path)
    notification_client = NotificationClient(config_store)

    app.config["CONFIG_STORE"] = config_store
    app.config["NOTIFICATION_CLIENT"] = notification_client

    @app.get("/")
    def index() -> str:
        config = config_store.load()
        state = notification_client.get_state()
        all_topics = sorted(
            set(state["available_topics"]) | set(config.topics.keys()) | {"general"}
        )
        return render_template(
            "index.html",
            config=config,
            state=state,
            all_topics=all_topics,
        )

    @app.post("/save")
    def save_config() -> Any:
        current_config = config_store.load()
        raw_topics = request.form.get("topics", "")
        form_topics = [item.strip() for item in raw_topics.splitlines() if item.strip()]
        topics = _build_topics_config(form_topics, current_config.topics, request.form)

        config = AppConfig(
            server_url=request.form.get("server_url", "http://localhost:8080")
            .strip()
            .rstrip("/"),
            jwt_token=request.form.get("jwt_token", "").strip(),
            poll_interval_seconds=max(2, int(request.form.get("poll_interval_seconds", "10"))),
            notify_title_prefix=request.form.get("notify_title_prefix", "Notification").strip()
            or "Notification",
            default_notification_command=request.form.get(
                "default_notification_command", "notify-send"
            ).strip()
            or "notify-send",
            topics=topics,
        )

        config_store.save(config)
        notification_client.restart()
        return redirect(url_for("index"))

    @app.post("/refresh-topics")
    def refresh_topics() -> Any:
        topics, error = notification_client.fetch_topics_now()
        if not error:
            config = config_store.load()
            merged_topics = dict(config.topics)
            for topic_name in topics:
                merged_topics.setdefault(topic_name, TopicConfig())
            merged_topics.setdefault("general", TopicConfig())
            config.topics = dict(sorted(merged_topics.items()))
            config_store.save(config)
        return redirect(url_for("index"))

    @app.post("/restart")
    def restart_service() -> Any:
        notification_client.restart()
        threading.Thread(
            target=_delayed_exec_restart,
            args=(config_path,),
            daemon=True,
        ).start()
        return redirect(url_for("index"))

    return app


def _delayed_exec_restart(config_path: Path) -> None:
    time.sleep(1)
    env = os.environ.copy()
    env["APP_CONFIG_PATH"] = str(config_path)
    os.execve(sys.executable, [sys.executable, str(BASE_DIR / "main.py")], env)


def main() -> None:
    config_path = Path(os.environ.get("APP_CONFIG_PATH", str(CONFIG_PATH)))
    app = create_app(config_path)
    notification_client = app.config["NOTIFICATION_CLIENT"]
    notification_client.start()
    host = os.environ.get("APP_HOST", "127.0.0.1")
    port = int(os.environ.get("APP_PORT", "5000"))
    app.run(host=host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
