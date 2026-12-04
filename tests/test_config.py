from memweave.config import Settings


def test_env_provider_routes_are_independent(monkeypatch, tmp_path):
    lines = []
    prefixes = ("CHAT", "CONSOLIDATION", "EMBEDDING")
    for prefix in prefixes:
        for suffix, value in (
            ("BASE_URL", f"https://{prefix.lower()}.invalid/v1"),
            ("API_KEY", f"offline-{prefix.lower()}"),
            ("MODEL", f"{prefix.lower()}-model"),
        ):
            variable = f"{prefix}_{suffix}"
            monkeypatch.delenv(variable, raising=False)
            lines.append(f"{variable}={value}")
    env_file = tmp_path / ".env"
    env_file.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setenv("MEMWEAVE_MODE", "fake")
    monkeypatch.setenv("EMBEDDING_MODEL", "embedding-override")
    settings = Settings.from_env(env_file)
    for prefix in prefixes:
        route = getattr(settings, prefix.lower())
        assert route.base_url == f"https://{prefix.lower()}.invalid/v1"
        assert route.api_key == f"offline-{prefix.lower()}"
        assert route.model == ("embedding-override" if prefix == "EMBEDDING" else f"{prefix.lower()}-model")
