"""Sample-data commands stop on the live server before touching anything."""
import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("command,options", [
    ("seed_tengasale_users", {}), ("seed_tengasale_demo", {}), ("seed_tengasale", {}), ("seed_portal_demo", {}),
    ("device_lock_test_mock", {}), ("seed_malawi_locations", {"clear": True})])
def test_refused_on_the_live_server(command, options, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    before = get_user_model().objects.count()
    with pytest.raises(CommandError, match="live server"):
        call_command(command, **options)
    assert get_user_model().objects.count() == before
