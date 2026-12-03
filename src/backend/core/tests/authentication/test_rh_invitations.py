"""Assistant RH invitation import and confirmation."""

import json
import re
from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.core.management import CommandError, call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

import httpx
import pytest
import respx
from lasuite.oidc_login.backends import OIDCAuthenticationBackend as SuiteBackend
from mozilla_django_oidc.auth import OIDCAuthenticationBackend as MozillaBackend

from core.authentication import invitations
from core.authentication.backends import OIDCAuthenticationBackend
from core.factories import UserFactory
from core.management.commands import import_rh_invitations
from core.models import AssistantRHInvitation, MinistryGrant, User

pytestmark = pytest.mark.django_db


@pytest.fixture(name="corpus_group")
def fixture_corpus_group():
    """Create a group that grants access to the test corpus."""
    group = Group.objects.create(name="Corpus MASA")
    MinistryGrant.objects.create(group=group, ministry="masa")
    return group


@pytest.fixture(name="invite")
def fixture_invite(corpus_group, settings):
    """Enable invitations and prepare a pending invitation with in-memory email."""
    settings.ASSISTANT_RH_ENABLED = True
    settings.ASSISTANT_RH_OIDC_ENABLED = True
    settings.ASSISTANT_RH_INVITATIONS_ENABLED = True
    settings.OIDC_OP_URL = "https://issuer.test"
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    invitation = AssistantRHInvitation.objects.create(
        email="agent@example.org",
        expires_at=timezone.now() + timedelta(days=1),
    )
    invitation.groups.add(corpus_group)
    return invitation


def test_import_preview_apply_and_reimport(tmp_path, corpus_group):
    """Preview and import without duplicating invitations or enrolling existing accounts."""
    UserFactory(admin_email="existing@example.org")
    csv_path = tmp_path / "agents.csv"
    csv_path.write_text(
        "email\nAgent@Example.org\nagent@example.org\nexisting@example.org\n",
        encoding="utf-8",
    )
    report = StringIO()
    call_command("import_rh_invitations", csv_path, group=corpus_group.name, stdout=report)
    assert "would import" in report.getvalue()
    assert "duplicate" in report.getvalue()
    assert "manual review" in report.getvalue()
    assert not AssistantRHInvitation.objects.exists()

    for _ in range(2):
        call_command("import_rh_invitations", csv_path, group=corpus_group.name, apply=True)
    assert AssistantRHInvitation.objects.get().email == "agent@example.org"

    csv_path.write_text("email\nnew@example.org\ninvalid\n", encoding="utf-8")
    with pytest.raises(CommandError, match="line 3"):
        call_command("import_rh_invitations", csv_path, group=corpus_group.name, apply=True)
    assert AssistantRHInvitation.objects.count() == 1


def test_import_uses_stable_order_and_reports_only_on_success(tmp_path, corpus_group, monkeypatch):
    """Roll back the whole import without reporting individual successes after a failure."""
    csv_path = tmp_path / "agents.csv"
    csv_path.write_text("email\nb@example.org\na@example.org\n", encoding="utf-8")
    report = StringIO()
    visited = []
    invitation_status = import_rh_invitations.invitation_status

    def fail_second_address(email, group, **options):
        visited.append(email)
        if len(visited) == 2:
            raise CommandError("Import interrupted")
        return invitation_status(email, group, **options)

    monkeypatch.setattr(import_rh_invitations, "invitation_status", fail_second_address)
    with pytest.raises(CommandError, match="Import interrupted"):
        call_command(
            "import_rh_invitations", csv_path, group=corpus_group.name, apply=True, stdout=report
        )

    assert visited == ["a@example.org", "b@example.org"]
    assert report.getvalue() == ""
    assert not AssistantRHInvitation.objects.exists()


@pytest.mark.parametrize("state", ["expired", "active", "used"])
def test_import_renew_expired_invitation(tmp_path, corpus_group, state):
    """Only an explicit apply can renew an expired, unused invitation."""
    now = timezone.now()
    former_group = Group.objects.create(name="Former corpus")
    invitation = AssistantRHInvitation.objects.create(
        email="agent@example.org",
        expires_at=now + timedelta(days=1 if state == "active" else -1),
        accepted_at=now - timedelta(days=2) if state == "used" else None,
        challenge_expires_at=now - timedelta(days=1),
        challenge_digest="old-digest",
        attempts=3,
    )
    invitation.groups.add(former_group)
    original_expiry = invitation.expires_at
    csv_path = tmp_path / "agents.csv"
    csv_path.write_text(f"email\n{invitation.email}\n", encoding="utf-8")

    def run_import(*, apply=False, renew_expired=False):
        report = StringIO()
        call_command(
            "import_rh_invitations",
            csv_path,
            group=corpus_group.name,
            apply=apply,
            renew_expired=renew_expired,
            stdout=report,
        )
        invitation.refresh_from_db()
        return report.getvalue()

    if state == "expired":
        assert "expired invitation (use --renew-expired)" in run_import(apply=True)
        assert "would renew expired invitation" in run_import(renew_expired=True)
        assert invitation.expires_at == original_expiry
        assert list(invitation.groups.all()) == [former_group]

        assert "renewed expired invitation" in run_import(apply=True, renew_expired=True)
        assert invitation.expires_at >= now + timedelta(days=30)
        assert list(invitation.groups.all()) == [corpus_group]
        assert invitation.challenge_expires_at is None
        assert invitation.challenge_digest == ""
        assert invitation.attempts == 0
    else:
        expected = "used invitation" if state == "used" else "existing invitation"
        assert expected in run_import(apply=True, renew_expired=True)
        assert invitation.expires_at == original_expiry
        assert list(invitation.groups.all()) == [former_group]


def test_import_cli_supports_multiple_groups(tmp_path, corpus_group):
    """CLI --group can be repeated to attach multiple corpus groups to each invitation."""
    second_group = Group.objects.create(name="Corpus MATTE")
    MinistryGrant.objects.create(group=second_group, ministry="matte")
    csv_path = tmp_path / "agents.csv"
    csv_path.write_text("email\nmulti@example.org\n", encoding="utf-8")

    call_command(
        "import_rh_invitations",
        csv_path,
        "--group",
        corpus_group.name,
        "--group",
        second_group.name,
        "--apply",
    )
    invitation = AssistantRHInvitation.objects.get(email="multi@example.org")
    assert set(invitation.groups.all()) == {corpus_group, second_group}


def start_invitation(invite, rf, client):
    """Start the confirmation flow and return the code captured by the mail backend."""
    request = rf.get("/")
    request.session = client.session
    backend = OIDCAuthenticationBackend()
    with pytest.raises(invitations.InvitationRequired) as exc:
        backend.create_user({"sub": "new-proconnect-sub", "email": invite.email.upper()})
    assert invitations.start(request, exc.value.claims)
    request.session.save()
    return mail.outbox[-1].body.split()[3].rstrip(".")


@pytest.fixture(name="oidc_callback")
def fixture_oidc_callback(invite, settings, monkeypatch):
    """Run the callback with ProConnect's token exchange and UserInfo stubbed."""
    settings.LOGIN_REDIRECT_URL = "/"
    settings.LOGIN_REDIRECT_URL_FAILURE = "/"
    monkeypatch.setattr(
        MozillaBackend,
        "get_token",
        lambda *_: {"id_token": "test-id-token", "access_token": "test-access-token"},
    )
    monkeypatch.setattr(
        OIDCAuthenticationBackend, "verify_token", lambda *_, **__: {"sub": "new-proconnect-sub"}
    )
    monkeypatch.setattr(
        SuiteBackend,
        "get_userinfo",
        lambda *_: {"sub": "new-proconnect-sub", "email": invite.email},
    )

    def callback(client, state):
        session = client.session
        session["oidc_states"] = {state: {"nonce": "test-nonce", "code_verifier": "verifier"}}
        session.save()
        return client.get(
            reverse("oidc_authentication_callback"), {"code": "oidc-code", "state": state}
        )

    return callback


def test_confirmation_checks_browser_csrf_and_replay(invite, oidc_callback):
    """Open an admitted session only after confirmation in the original browser."""
    client = Client(enforce_csrf_checks=True)
    url = reverse("assistant-rh-proconnect-confirm")
    assert oidc_callback(client, "first-state").url == url
    assert "oidc_id_token" not in client.session
    assert "_auth_user_id" not in client.session
    code = mail.outbox[-1].body.split()[3].rstrip(".")
    assert mail.outbox[-1].to == [invite.email]
    html_alternatives = [
        content
        for content, mimetype in getattr(mail.outbox[-1], "alternatives", [])
        if mimetype == "text/html"
    ]
    assert len(html_alternatives) == 1
    assert code in html_alternatives[0]
    assert "#000091" in html_alternatives[0]
    assert "L’Assistant RH" in html_alternatives[0]
    assert not User.objects.filter(sub="new-proconnect-sub").exists()
    resume = reverse("assistant-rh-proconnect-login")
    assert Client().post(url, {"code": code}).url == resume
    assert client.post(url, {"code": code}).status_code == 403

    response = client.get(url)
    html = response.content.decode()
    assert "Saisissez le code" in html
    assert "L’Assistant RH" in html
    assert "République" in html
    directives = dict(
        directive.strip().split(" ", 1)
        for directive in response["Content-Security-Policy"].split(";")
    )
    nonce = re.search(r'<style nonce="([^" ]+)">', html)[1]
    assert directives["form-action"] == "'self'"
    assert directives["style-src"] == f"'nonce-{nonce}'"
    assert directives["script-src"] == "'none'"
    assert directives["img-src"] == "'none'"
    csrf = client.cookies["csrftoken"].value
    response = client.post(url, {"code": code}, HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 200
    assert f'content="0;url={resume}"' in response.content.decode()

    invite.refresh_from_db()
    assert invite.accepted_at
    user = User.objects.get(sub="new-proconnect-sub")
    assert user.assistant_rh_admitted and not user.has_usable_password()
    assert list(user.groups.all()) == list(invite.groups.all())
    assert client.post(url, {"code": code}, HTTP_X_CSRFTOKEN=csrf).url == resume
    assert User.objects.filter(email=invite.email).count() == 1
    assert oidc_callback(client, "second-state").url == "/"
    assert client.session["_auth_user_id"] == str(user.pk)
    assert client.session["oidc_id_token"] == "test-id-token"


def test_invitation_callback_preserves_active_session_tokens(client, settings, oidc_callback):
    """Keep the active account's OIDC tokens when a new identity needs an invitation."""
    settings.OIDC_STORE_ACCESS_TOKEN = True
    user = UserFactory(assistant_rh_admitted=True)
    client.force_login(user, backend="core.authentication.backends.OIDCAuthenticationBackend")
    session = client.session
    session["oidc_id_token"] = "active-id-token"
    session["oidc_access_token"] = "active-access-token"
    session.save()

    assert oidc_callback(client, "invited-state").url == "/unauthorized/"
    session = client.session
    assert session["_auth_user_id"] == str(user.pk)
    assert session["oidc_id_token"] == "active-id-token"
    assert session["oidc_access_token"] == "active-access-token"
    assert invitations.SESSION_KEY not in session


@pytest.mark.parametrize("blocker", ["attempts", "expiry", "existing_local", "group"])
def test_confirmation_rejects_invalid_activation(invite, rf, client, blocker):
    """Keep the invitation pending when a redemption precondition fails."""
    code = start_invitation(invite, rf, client)
    pending = client.session[invitations.SESSION_KEY]
    create_user = OIDCAuthenticationBackend().create_oidc_user
    if blocker == "attempts":
        for _ in range(invitations.MAX_ATTEMPTS):
            assert not invitations.confirm(pending, "incorrect", create_user)
    elif blocker == "expiry":
        AssistantRHInvitation.objects.filter(pk=invite.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
    elif blocker == "existing_local":
        UserFactory(admin_email=invite.email.upper())
    else:
        MinistryGrant.objects.filter(group__in=invite.groups.all()).delete()

    assert not invitations.confirm(pending, code, create_user)
    assert not User.objects.filter(sub="new-proconnect-sub").exists()
    invite.refresh_from_db()
    assert invite.accepted_at is None


def test_confirmation_grants_all_assigned_groups_and_rejects_partial_ineligibility(
    invite, rf, client
):
    """Redeeming a multi-group invitation assigns all groups, or rejects if any becomes invalid."""
    second_group = Group.objects.create(name="Corpus MATTE")
    MinistryGrant.objects.create(group=second_group, ministry="matte")
    invite.groups.add(second_group)

    code = start_invitation(invite, rf, client)
    pending = client.session[invitations.SESSION_KEY]
    create_user = OIDCAuthenticationBackend().create_oidc_user

    # Adding a Django permission to one of the assigned groups blocks redemption.
    second_group.permissions.add(Permission.objects.first())
    assert not invitations.confirm(pending, code, create_user)
    assert not User.objects.filter(sub="new-proconnect-sub").exists()

    second_group.permissions.clear()
    assert invitations.confirm(pending, code, create_user)
    user = User.objects.get(sub="new-proconnect-sub")
    assert set(user.groups.all()) == set(invite.groups.all())


def test_one_email_per_challenge_window(invite, rf, client):
    """Keep one active code per invitation even across browser sessions."""
    start_invitation(invite, rf, client)
    other_request = rf.get("/")
    other_request.session = Client().session
    assert not invitations.start(other_request, {"sub": "other-sub", "email": invite.email})
    assert len(mail.outbox) == 1


def test_mail_failure_allows_retry_after_short_cooldown(invite, rf, client, monkeypatch):
    """Permit a fresh code after the mail failure cooldown elapses."""
    request = rf.get("/")
    request.session = client.session
    claims = {"sub": "new-proconnect-sub", "email": invite.email}
    with monkeypatch.context() as patch:
        patch.setattr(invitations, "send_mail", lambda *args, **kwargs: 0)
        assert not invitations.start(request, claims)
    invite.refresh_from_db()
    assert not invite.challenge_digest
    assert invitations.SESSION_KEY not in request.session
    assert not invitations.start(request, claims)

    AssistantRHInvitation.objects.filter(pk=invite.pk).update(
        challenge_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert invitations.start(request, claims)
    assert mail.outbox[-1].to == [invite.email]


@respx.mock
def test_scaleway_tem_failure_keeps_invitation_pending_and_allows_retry(
    invite, settings, rf, client
):
    """Keep invitation pending on TEM API error and succeed on retry after cooldown."""
    settings.EMAIL_BACKEND = "core.mail.ScalewayTEMEmailBackend"
    settings.EMAIL_FROM = "Assistant RH <ne-pas-repondre@staging.assistant-rh.beta.gouv.fr>"
    settings.SCW_TEM_API_URL = "https://api.scaleway.com"
    settings.SCW_TEM_REGION = "fr-par"
    settings.SCW_TEM_PROJECT_ID = "c1d3f629-d08d-439d-ba76-f115ea06e579"
    settings.SCW_TEM_SECRET_KEY = "00000000-0000-0000-0000-000000000001"
    endpoint = "https://api.scaleway.com/transactional-email/v1alpha1/regions/fr-par/emails"
    route = respx.post(endpoint).mock(
        side_effect=[
            httpx.Response(503, json={"message": "temporary outage"}),
            httpx.Response(200, json={"emails": [{"id": "tem-1", "status": "sending"}]}),
        ]
    )

    request = rf.get("/")
    request.session = client.session
    claims = {"sub": "new-proconnect-sub", "email": invite.email}
    assert not invitations.start(request, claims)
    invite.refresh_from_db()
    assert invite.accepted_at is None
    assert not invite.challenge_digest
    assert invitations.SESSION_KEY not in request.session

    AssistantRHInvitation.objects.filter(pk=invite.pk).update(
        challenge_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert invitations.start(request, claims)
    assert route.call_count == 2
    payload = json.loads(route.calls.last.request.content)
    assert payload["to"] == [{"email": invite.email}]
    assert payload["from"] == {
        "email": "ne-pas-repondre@staging.assistant-rh.beta.gouv.fr",
        "name": "Assistant RH",
    }
    code = payload["text"].split()[3].rstrip(".")
    assert code in payload["html"]
    assert "#000091" in payload["html"]
    assert "L’Assistant RH" in payload["html"]
    assert invitations.confirm(
        request.session[invitations.SESSION_KEY],
        code,
        OIDCAuthenticationBackend().create_oidc_user,
    )
    invite.refresh_from_db()
    assert invite.accepted_at is not None
