import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from main import AppConfig, ConfigStore, NotificationClient, TopicConfig, create_app


class ConfigStoreTests(unittest.TestCase):
    def test_missing_file_is_created_automatically(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "nested" / "config.json"

            store = ConfigStore(config_path)

            self.assertTrue(config_path.exists())
            loaded = store.load()
            self.assertEqual(loaded.server_url, "http://localhost:8080")

    def test_load_normalizes_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            store = ConfigStore(config_path)
            store.save(
                AppConfig(
                    server_url="http://localhost:8080/",
                    jwt_token="abc",
                    poll_interval_seconds=1,
                    topics={"alpha": TopicConfig(enabled=True, command="echo 1")},
                )
            )

            loaded = store.load()

            self.assertEqual(loaded.server_url, "http://localhost:8080")
            self.assertEqual(loaded.poll_interval_seconds, 2)
            self.assertTrue(loaded.topics["alpha"].enabled)
            self.assertEqual(loaded.topics["alpha"].command, "echo 1")


class NotificationClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.temp_dir.name) / "config.json"
        self.store = ConfigStore(self.config_path)
        self.client = NotificationClient(self.store)
        self.config = AppConfig(server_url="http://server.test", jwt_token="token")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @patch("main.requests.get")
    def test_general_topic_uses_common_endpoint(self, mock_get: MagicMock) -> None:
        response = MagicMock()
        response.json.return_value = {"messages": []}
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        self.client._fetch_messages(self.config, "general")

        mock_get.assert_called_once_with(
            "http://server.test/api/messages",
            headers={"accept": "application/json", "authorization": "Bearer token"},
            timeout=15,
        )

    @patch("main.requests.get")
    def test_named_topic_uses_topic_endpoint(self, mock_get: MagicMock) -> None:
        response = MagicMock()
        response.json.return_value = {"messages": []}
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        self.client._fetch_messages(self.config, "alpha")

        mock_get.assert_called_once_with(
            "http://server.test/api/messages/alpha",
            headers={"accept": "application/json", "authorization": "Bearer token"},
            timeout=15,
        )

    @patch.object(NotificationClient, "_run_topic_command")
    @patch.object(NotificationClient, "_show_notification")
    @patch.object(NotificationClient, "_fetch_messages")
    def test_poll_enabled_topics_skips_unknown_non_general_topics(
        self,
        mock_fetch_messages: MagicMock,
        mock_show_notification: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        config = AppConfig(
            topics={
                "alpha": TopicConfig(enabled=True),
                "ghost": TopicConfig(enabled=True),
                "general": TopicConfig(enabled=True),
            }
        )
        mock_fetch_messages.side_effect = [
            [{"id": 1, "content": "A"}],
            [{"id": 2, "content": "B"}],
        ]

        self.client._poll_enabled_topics(config, ["alpha"])

        self.assertEqual(mock_fetch_messages.call_count, 2)
        self.assertEqual(mock_show_notification.call_count, 2)
        self.assertEqual(mock_run_command.call_count, 2)

    @patch("main.subprocess.Popen")
    @patch("main.subprocess.run")
    def test_handlers_launch_notification_and_topic_command(
        self,
        mock_run: MagicMock,
        mock_popen: MagicMock,
    ) -> None:
        config = AppConfig(
            default_notification_command="notify-send -u critical",
            topics={"fire-secure": TopicConfig(enabled=True, command="mpg123 /tmp/a.mp3")},
        )
        message = {
            "id": 17,
            "content": "alarm",
            "created_at": "2026-03-20 22:07:55",
            "sender_id": 3,
        }

        self.client._show_notification(config, "fire-secure", message)
        self.client._run_topic_command(config, "fire-secure", message)

        mock_run.assert_called_once_with(
            ["notify-send", "-u", "critical", "Notification: fire-secure", "alarm"],
            check=False,
        )
        popen_args = mock_popen.call_args.kwargs
        self.assertEqual(mock_popen.call_args.args[0], ["mpg123", "/tmp/a.mp3"])
        self.assertEqual(popen_args["env"]["NOTIFY_TOPIC"], "fire-secure")
        self.assertEqual(popen_args["env"]["NOTIFY_MESSAGE_CONTENT"], "alarm")


class FlaskAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.temp_dir.name) / "config.json"
        self.app = create_app(self.config_path)
        self.client = self.app.test_client()
        self.store: ConfigStore = self.app.config["CONFIG_STORE"]

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_save_route_persists_topics_and_settings(self) -> None:
        response = self.client.post(
            "/save",
            data={
                "server_url": "http://example.com/",
                "jwt_token": "jwt",
                "poll_interval_seconds": "5",
                "notify_title_prefix": "Alerts",
                "default_notification_command": "notify-send",
                "topics": "alpha\ngeneral\n",
                "enabled::alpha": "on",
                "command::alpha": "echo alpha",
                "enabled::general": "on",
                "command::general": "echo general",
            },
        )

        self.assertEqual(response.status_code, 302)
        saved = self.store.load()
        self.assertEqual(saved.server_url, "http://example.com")
        self.assertTrue(saved.topics["alpha"].enabled)
        self.assertEqual(saved.topics["alpha"].command, "echo alpha")
        self.assertTrue(saved.topics["general"].enabled)

    def test_refresh_topics_merges_server_topics(self) -> None:
        notification_client: NotificationClient = self.app.config["NOTIFICATION_CLIENT"]
        self.store.save(AppConfig(topics={"alpha": TopicConfig(enabled=True, command="echo")}))

        with patch.object(
            notification_client,
            "fetch_topics_now",
            return_value=(["beta", "default"], ""),
        ):
            response = self.client.post("/refresh-topics")

        self.assertEqual(response.status_code, 302)
        saved = self.store.load()
        self.assertIn("alpha", saved.topics)
        self.assertIn("beta", saved.topics)
        self.assertIn("default", saved.topics)
        self.assertIn("general", saved.topics)


if __name__ == "__main__":
    unittest.main()
