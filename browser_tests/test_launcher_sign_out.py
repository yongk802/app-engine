"""Use real public-origin forms and cookie handling with synthetic local accounts."""
import secrets

import pytest
from playwright.sync_api import expect

from app_engine.public_origin import Accounts


@pytest.mark.parametrize(("role", "refused"), [
    pytest.param("owner", False, id="owner"),
    pytest.param("player", False, id="player"),
    pytest.param("owner", True, id="refusal"),
])
def test_sign_out_uses_launcher_origin_without_sending_the_page_url(engine_server, browser_page, role, refused):
    engine = engine_server
    engine.add_app("browser-notes")
    engine.url = f"http://play.localhost:{engine.port}"
    secret, password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    engine.env.update(APP_ENGINE_PUBLIC_ORIGIN=engine.url, APP_ENGINE_ADMIN_SECRET=secret)
    if role == "player":
        accounts = Accounts.load(engine.state)
        _, invite = accounts.create_player("fixture-player", ["browser-notes"])
        _, initial = accounts.redeem_invite(invite, password)
        accounts.revoke_session(initial)
    login = "/admin" if role == "owner" else "/sign-in"
    end = "/admin/sign-out" if role == "owner" else "/sign-out"
    engine.start()
    with browser_page(engine) as page:
        page.goto(engine.url + login)
        if role == "owner":
            page.get_by_placeholder("Admin secret").fill(secret)
        else:
            page.get_by_placeholder("Username", exact=True).fill("fixture-player")
            page.get_by_placeholder("Password", exact=True).fill(password)
        page.get_by_role("button", name="Sign in", exact=True).click()
        expect(page.locator('#applist > button[data-app-id="browser-notes"]')).to_be_visible()
        page.goto(engine.url + "/?check=private")
        button = page.get_by_role("button", name="Sign out", exact=True)
        if refused:
            # A refused request must not make an authenticated page look signed out.
            page.route(engine.url + end, lambda route: route.fulfill(status=403), times=1)
            button.click()
            expect(page.get_by_role("alert")).to_have_text("Could not confirm sign-out. Refresh to check your session.")
            expect(button).to_be_enabled()
            assert page.evaluate("async () => (await fetch('/api/apps')).status") == 200
        with page.expect_response(engine.url + end) as submit:
            button.click()
        assert submit.value.request.method == "POST"
        assert submit.value.request.header_value("referer") is None
        assert submit.value.request.header_value("origin") == engine.url
        assert submit.value.status == 303
        expect(page).to_have_url(engine.url + login)
        assert not any(c["name"] == "app_engine_session" for c in page.context.cookies())
        assert page.evaluate("async () => (await fetch('/api/apps')).status") == 401
