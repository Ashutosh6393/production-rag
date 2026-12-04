from unittest.mock import Mock

import uvicorn

from app.api.__main__ import main


def test_main_starts_local_api_server(monkeypatch) -> None:
    run = Mock()
    monkeypatch.setattr(uvicorn, "run", run)

    main()

    run.assert_called_once_with("app.api.app:app", host="127.0.0.1", port=8000)
