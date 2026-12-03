"""Django admin management and 2-step CSV import tests for Assistant RH invitations."""

from datetime import timedelta

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

import pytest

from core.admin import AssistantRHInvitationAdmin
from core.authentication import invitations
from core.factories import UserFactory
from core.models import AssistantRHInvitation, MinistryGrant

pytestmark = pytest.mark.django_db


@pytest.fixture(name="superuser")
def fixture_superuser():
    """Return an active superuser allowed to manage invitations in Django admin."""
    return UserFactory(admin_email="superadmin@example.org", is_staff=True, is_superuser=True)


@pytest.fixture(name="staff_user")
def fixture_staff_user():
    """Return an active non-superuser staff account (even with model permissions)."""
    user = UserFactory(admin_email="staff@example.org", is_staff=True, is_superuser=False)
    user.user_permissions.add(
        *Permission.objects.filter(content_type__model="assistantrhinvitation")
    )
    return user


@pytest.fixture(name="corpus_group")
def fixture_corpus_group():
    """Create an eligible RH corpus group with MinistryGrant and no Django permissions."""
    group = Group.objects.create(name="Corpus MASA")
    MinistryGrant.objects.create(group=group, ministry="masa")
    return group


@pytest.fixture(name="other_corpus_group")
def fixture_other_corpus_group():
    """Create a second eligible RH corpus group."""
    group = Group.objects.create(name="Corpus MATTE")
    MinistryGrant.objects.create(group=group, ministry="matte")
    return group


@pytest.fixture(name="multi_grant_group")
def fixture_multi_grant_group():
    """Create an eligible group carrying multiple MinistryGrant entitlements."""
    group = Group.objects.create(name="Corpus Multi")
    MinistryGrant.objects.create(group=group, ministry="masa")
    MinistryGrant.objects.create(group=group, ministry="matte")
    return group


@pytest.fixture(name="ineligible_group")
def fixture_ineligible_group():
    """Create a group that carries Django permissions alongside a corpus grant."""
    group = Group.objects.create(name="Privileged Group")
    MinistryGrant.objects.create(group=group, ministry="mi")
    group.permissions.add(Permission.objects.first())
    return group


@pytest.fixture(name="plain_group")
def fixture_plain_group():
    """Create a Django group with no MinistryGrant."""
    return Group.objects.create(name="No Grant Group")


def _csv_upload(content, *, filename="agents.csv", encoding="utf-8"):
    data = content.encode(encoding) if isinstance(content, str) else content
    return SimpleUploadedFile(filename, data, content_type="text/csv")


def test_admin_permissions_restricted_to_active_superusers(client, staff_user, corpus_group):
    """Non-superuser staff and regular users cannot access invitation admin or CSV import."""
    invitation = AssistantRHInvitation.objects.create(
        email="invited@example.org",
        expires_at=timezone.now() + timedelta(days=10),
    )
    invitation.groups.add(corpus_group)
    urls = [
        reverse("admin:core_assistantrhinvitation_changelist"),
        reverse("admin:core_assistantrhinvitation_add"),
        reverse("admin:core_assistantrhinvitation_change", args=[invitation.pk]),
        reverse("admin:core_assistantrhinvitation_delete", args=[invitation.pk]),
        reverse("admin:core_assistantrhinvitation_import_csv"),
    ]
    client.force_login(staff_user)
    for url in urls:
        assert client.get(url).status_code == 403

    regular_user = UserFactory(admin_email="regular@example.org", is_staff=False)
    client.force_login(regular_user)
    for url in urls:
        response = client.get(url)
        assert response.status_code == 302
        assert reverse("admin:login") in response.url


def test_changelist_filters_search_groups_display_and_hides_challenge_digest(
    client, superuser, corpus_group, other_corpus_group
):
    """Changelist shows groups with corpus grants, filters status, and hides challenge_digest."""
    now = timezone.now()
    pending = AssistantRHInvitation.objects.create(
        email="pending.agent@example.org",
        expires_at=now + timedelta(days=5),
        challenge_digest="secret-digest-should-never-render",
    )
    pending.groups.add(corpus_group, other_corpus_group)
    accepted = AssistantRHInvitation.objects.create(
        email="accepted.agent@example.org",
        expires_at=now + timedelta(days=5),
        accepted_at=now - timedelta(hours=1),
    )
    accepted.groups.add(corpus_group)
    expired = AssistantRHInvitation.objects.create(
        email="expired.agent@example.org",
        expires_at=now - timedelta(hours=1),
    )
    expired.groups.add(corpus_group)

    client.force_login(superuser)
    changelist_url = reverse("admin:core_assistantrhinvitation_changelist")
    response = client.get(changelist_url)
    assert response.status_code == 200
    body = response.content.decode()
    assert pending.email in body
    assert accepted.email in body
    assert expired.email in body
    assert "Corpus MASA (MASA)" in body
    assert "Corpus MATTE (MATTE)" in body
    assert "secret-digest-should-never-render" not in body

    for status_value, expected, hidden in [
        ("pending", [pending.email], [accepted.email, expired.email]),
        ("accepted", [accepted.email], [pending.email, expired.email]),
        ("expired", [expired.email], [pending.email, accepted.email]),
    ]:
        filtered = client.get(f"{changelist_url}?status={status_value}").content.decode()
        for email in expected:
            assert email in filtered
        for email in hidden:
            assert email not in filtered

    searched = client.get(f"{changelist_url}?q=pending.agent").content.decode()
    assert pending.email in searched
    assert accepted.email not in searched

    change_response = client.get(
        reverse("admin:core_assistantrhinvitation_change", args=[pending.pk])
    )
    assert change_response.status_code == 200
    assert "secret-digest-should-never-render" not in change_response.content.decode()


def test_multi_grant_group_is_deduplicated_and_selectable(
    client, superuser, multi_grant_group, corpus_group
):
    """Groups with multiple MinistryGrants appear once with all grants and save cleanly."""
    client.force_login(superuser)
    add_url = reverse("admin:core_assistantrhinvitation_add")

    add_get = client.get(add_url)
    assert add_get.status_code == 200
    add_html = add_get.content.decode()
    assert add_html.count("Corpus Multi (MASA, MATTE)") == 1
    assert "Corpus MASA (MASA)" in add_html

    response = client.post(
        add_url,
        {
            "email": "multi.grant@example.org",
            "groups": [multi_grant_group.pk, corpus_group.pk],
            "expires_at_0": "2026-12-30",
            "expires_at_1": "12:00:00",
        },
    )
    assert response.status_code == 302
    invitation = AssistantRHInvitation.objects.get(email="multi.grant@example.org")
    assert set(invitation.groups.all()) == {multi_grant_group, corpus_group}

    import_url = reverse("admin:core_assistantrhinvitation_import_csv")
    import_get = client.get(import_url)
    assert import_get.status_code == 200
    assert import_get.content.decode().count("Corpus Multi (MASA, MATTE)") == 1

    preview = client.post(
        import_url,
        {
            "groups": [multi_grant_group.pk],
            "csv_file": _csv_upload("email\ncsv.multi@example.org\n"),
        },
    )
    assert preview.status_code == 200
    assert preview.context["preview_groups"] == ["Corpus Multi (MASA, MATTE)"]

    confirm = client.post(
        import_url,
        {"action": "confirm", "preview_token": preview.context["preview_token"]},
    )
    assert confirm.status_code == 302
    csv_invite = AssistantRHInvitation.objects.get(email="csv.multi@example.org")
    assert list(csv_invite.groups.all()) == [multi_grant_group]


def test_single_invitation_add_edit_and_accepted_lock(
    client, superuser, corpus_group, ineligible_group, plain_group
):
    """Single-invitation form normalizes email, rejects duplicates, clears challenge, and locks."""
    other_corpus_group = Group.objects.create(name="Corpus MATTE")
    MinistryGrant.objects.create(group=other_corpus_group, ministry="matte")
    UserFactory(email="oidc.existing@example.org")
    UserFactory(admin_email="admin.existing@example.org")
    client.force_login(superuser)
    add_url = reverse("admin:core_assistantrhinvitation_add")

    # Rejects existing accounts and ineligible or empty groups.
    for bad_email in ("OIDC.Existing@Example.org", "Admin.Existing@Example.org"):
        response = client.post(
            add_url,
            {
                "email": bad_email,
                "groups": [corpus_group.pk],
                "expires_at_0": "2026-12-30",
                "expires_at_1": "12:00:00",
            },
        )
        assert response.status_code == 200
        assert not AssistantRHInvitation.objects.exists()

    for bad_groups in (
        [],
        [ineligible_group.pk],
        [plain_group.pk],
        [corpus_group.pk, plain_group.pk],
    ):
        response = client.post(
            add_url,
            {
                "email": "fresh.agent@example.org",
                "groups": bad_groups,
                "expires_at_0": "2026-12-30",
                "expires_at_1": "12:00:00",
            },
        )
        assert response.status_code == 200
        assert not AssistantRHInvitation.objects.exists()

    # Valid creation normalizes email and attaches multiple groups.
    response = client.post(
        add_url,
        {
            "email": "  Fresh.Agent@Example.org ",
            "groups": [corpus_group.pk, other_corpus_group.pk],
            "expires_at_0": "2026-12-30",
            "expires_at_1": "12:00:00",
        },
    )
    assert response.status_code == 302
    invitation = AssistantRHInvitation.objects.get()
    assert invitation.email == "fresh.agent@example.org"
    assert set(invitation.groups.all()) == {corpus_group, other_corpus_group}

    # Mixed-case duplicate creation is rejected.
    dup_response = client.post(
        add_url,
        {
            "email": "FRESH.AGENT@example.org",
            "groups": [corpus_group.pk],
            "expires_at_0": "2026-12-30",
            "expires_at_1": "12:00:00",
        },
    )
    assert dup_response.status_code == 200
    assert "email" in dup_response.context["adminform"].form.errors
    assert AssistantRHInvitation.objects.count() == 1

    # Editing email on a pending invitation resets active challenge state.
    now = timezone.now()
    AssistantRHInvitation.objects.filter(pk=invitation.pk).update(
        challenge_expires_at=now + timedelta(minutes=5),
        challenge_digest="active-digest",
        attempts=3,
    )
    change_url = reverse("admin:core_assistantrhinvitation_change", args=[invitation.pk])
    edit_response = client.post(
        change_url,
        {
            "email": "Renamed.Agent@Example.org",
            "groups": [other_corpus_group.pk],
            "expires_at_0": "2026-12-30",
            "expires_at_1": "12:00:00",
        },
    )
    assert edit_response.status_code == 302
    invitation.refresh_from_db()
    assert invitation.email == "renamed.agent@example.org"
    assert list(invitation.groups.all()) == [other_corpus_group]
    assert invitation.challenge_expires_at is None
    assert invitation.challenge_digest == ""
    assert invitation.attempts == 0

    # Accepted invitations are strictly read-only (no save buttons on GET, 403 on POST).
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["accepted_at"])
    locked_get = client.get(change_url)
    assert locked_get.status_code == 200
    locked_html = locked_get.content.decode()
    assert 'name="_save"' not in locked_html
    assert 'name="_continue"' not in locked_html

    locked_post = client.post(
        change_url,
        {
            "email": "hijack@example.org",
            "groups": [corpus_group.pk],
            "expires_at_0": "2027-01-01",
            "expires_at_1": "00:00:00",
        },
    )
    assert locked_post.status_code == 403
    invitation.refresh_from_db()
    assert invitation.email == "renamed.agent@example.org"


def test_bulk_renew_expired_invitations_action(
    client, superuser, corpus_group, other_corpus_group, ineligible_group
):
    """Bulk action renews expired unused eligible invitations, checks accounts, and logs."""
    now = timezone.now()
    UserFactory(email="already.admitted@example.org")

    expired = AssistantRHInvitation.objects.create(
        email="expired@example.org",
        expires_at=now - timedelta(days=2),
        challenge_expires_at=now - timedelta(days=1),
        challenge_digest="old-digest",
        attempts=4,
    )
    expired.groups.add(corpus_group, other_corpus_group)

    expired_existing_account = AssistantRHInvitation.objects.create(
        email="already.admitted@example.org",
        expires_at=now - timedelta(days=2),
    )
    expired_existing_account.groups.add(corpus_group)

    active = AssistantRHInvitation.objects.create(
        email="active@example.org",
        expires_at=now + timedelta(days=3),
    )
    active.groups.add(corpus_group)

    accepted = AssistantRHInvitation.objects.create(
        email="used@example.org",
        expires_at=now - timedelta(days=5),
        accepted_at=now - timedelta(days=6),
    )
    accepted.groups.add(corpus_group)

    ineligible_expired = AssistantRHInvitation.objects.create(
        email="badgroup@example.org",
        expires_at=now - timedelta(days=1),
    )
    ineligible_expired.groups.add(corpus_group, ineligible_group)

    empty_groups_expired = AssistantRHInvitation.objects.create(
        email="nogroup@example.org",
        expires_at=now - timedelta(days=1),
    )

    client.force_login(superuser)
    changelist_url = reverse("admin:core_assistantrhinvitation_changelist")
    response = client.post(
        changelist_url,
        {
            "action": "renew_expired_invitations",
            "_selected_action": [
                str(expired.pk),
                str(expired_existing_account.pk),
                str(active.pk),
                str(accepted.pk),
                str(ineligible_expired.pk),
                str(empty_groups_expired.pk),
            ],
        },
    )
    assert response.status_code == 302

    expired.refresh_from_db()
    existing_before = expired_existing_account.expires_at
    active_before = active.expires_at
    accepted_before = accepted.expires_at
    ineligible_before = ineligible_expired.expires_at
    empty_before = empty_groups_expired.expires_at
    expired_existing_account.refresh_from_db()
    active.refresh_from_db()
    accepted.refresh_from_db()
    ineligible_expired.refresh_from_db()
    empty_groups_expired.refresh_from_db()

    assert expired.expires_at > now + timedelta(days=29)
    assert expired.challenge_expires_at is None
    assert expired.challenge_digest == ""
    assert expired.attempts == 0
    assert expired_existing_account.expires_at == existing_before
    assert active.expires_at == active_before
    assert accepted.expires_at == accepted_before
    assert ineligible_expired.expires_at == ineligible_before
    assert empty_groups_expired.expires_at == empty_before
    assert LogEntry.objects.filter(object_id=str(expired.pk)).exists()


@pytest.mark.parametrize(
    ("csv_body", "encoding"),
    [
        ("email\nAgent.One@Example.org\nagent.two@example.org\n", "utf-8"),
        ("email\r\nAgent.One@Example.org\r\nagent.two@example.org\r\n", "utf-8-sig"),
        ("email;\nAgent.One@Example.org;\nagent.two@example.org;\n", "utf-8"),
        ("email;;\nAgent.One@Example.org;;\nagent.two@example.org;;\n", "utf-8"),
    ],
)
def test_csv_import_two_step_preview_and_confirm(
    client, superuser, corpus_group, csv_body, encoding
):
    """Preview uses cache (not session), confirms once with multiple groups, and rejects replay."""
    other_corpus_group = Group.objects.create(name="Corpus MATTE")
    MinistryGrant.objects.create(group=other_corpus_group, ministry="matte")
    cache.clear()
    client.force_login(superuser)
    import_url = reverse("admin:core_assistantrhinvitation_import_csv")

    preview_response = client.post(
        import_url,
        {
            "groups": [corpus_group.pk, other_corpus_group.pk],
            "csv_file": _csv_upload(csv_body, encoding=encoding),
        },
    )
    assert preview_response.status_code == 200
    assert not AssistantRHInvitation.objects.exists()
    token = preview_response.context["preview_token"]
    assert token
    assert preview_response.context["preview_counts"]["imported"] == 2
    assert preview_response.context["preview_groups"] == [
        "Corpus MASA (MASA)",
        "Corpus MATTE (MATTE)",
    ]
    # Payload is stored in cache, never in the cookie/session store.
    assert AssistantRHInvitationAdmin.PREVIEW_CACHE_PREFIX not in str(dict(client.session))
    cache_key = f"{AssistantRHInvitationAdmin.PREVIEW_CACHE_PREFIX}:{superuser.pk}:{token}"
    assert cache.get(cache_key) is not None

    confirm_response = client.post(
        import_url,
        {"action": "confirm", "preview_token": token},
    )
    assert confirm_response.status_code == 302
    assert confirm_response.url == reverse("admin:core_assistantrhinvitation_changelist")
    assert cache.get(cache_key) is None
    assert sorted(AssistantRHInvitation.objects.values_list("email", flat=True)) == [
        "agent.one@example.org",
        "agent.two@example.org",
    ]
    for invitation in AssistantRHInvitation.objects.all():
        assert set(invitation.groups.all()) == {corpus_group, other_corpus_group}

    # Replaying the single-use preview token fails cleanly without modifying data.
    replay_response = client.post(
        import_url,
        {"action": "confirm", "preview_token": token},
        follow=True,
    )
    assert replay_response.status_code == 200
    assert "expired" in replay_response.content.decode().lower()


def test_csv_import_renew_expired_and_mixed_statuses(
    client, superuser, corpus_group, other_corpus_group
):
    """CSV import handles mixed statuses, web-friendly labels, and multi-group renewal."""
    cache.clear()
    now = timezone.now()
    UserFactory(admin_email="existing.user@example.org")
    expired = AssistantRHInvitation.objects.create(
        email="expired.user@example.org",
        expires_at=now - timedelta(days=1),
        challenge_digest="old",
        attempts=2,
    )
    expired.groups.add(corpus_group)
    active = AssistantRHInvitation.objects.create(
        email="active.user@example.org",
        expires_at=now + timedelta(days=10),
    )
    active.groups.add(corpus_group)
    used = AssistantRHInvitation.objects.create(
        email="used.user@example.org",
        expires_at=now - timedelta(days=1),
        accepted_at=now - timedelta(days=2),
    )
    used.groups.add(corpus_group)

    csv_body = (
        "email\n"
        "new.user@example.org\n"
        "New.User@Example.org\n"
        "existing.user@example.org\n"
        "expired.user@example.org\n"
        "active.user@example.org\n"
        "used.user@example.org\n"
    )
    client.force_login(superuser)
    import_url = reverse("admin:core_assistantrhinvitation_import_csv")

    # Without renew_expired, preview labels expired rows cleanly without CLI flags.
    preview_no_renew = client.post(
        import_url,
        {
            "groups": [other_corpus_group.pk],
            "csv_file": _csv_upload(csv_body),
        },
    )
    assert preview_no_renew.status_code == 200
    preview_html = preview_no_renew.content.decode()
    assert "--renew-expired" not in preview_html
    assert preview_no_renew.context["preview_counts"]["expired"] == 1

    preview = client.post(
        import_url,
        {
            "groups": [corpus_group.pk, other_corpus_group.pk],
            "csv_file": _csv_upload(csv_body),
            "renew_expired": "on",
        },
    )
    assert preview.status_code == 200
    counts = preview.context["preview_counts"]
    assert counts["imported"] == 1
    assert counts["renewed"] == 1
    assert counts["existing"] == 1
    assert counts["used"] == 1
    assert counts["manual_review"] == 1
    assert counts["duplicates"] == 1
    assert not AssistantRHInvitation.objects.filter(email="new.user@example.org").exists()

    confirm = client.post(
        import_url,
        {"action": "confirm", "preview_token": preview.context["preview_token"]},
    )
    assert confirm.status_code == 302
    created_invite = AssistantRHInvitation.objects.get(email="new.user@example.org")
    assert set(created_invite.groups.all()) == {corpus_group, other_corpus_group}
    expired.refresh_from_db()
    assert set(expired.groups.all()) == {corpus_group, other_corpus_group}
    assert expired.expires_at > now + timedelta(days=29)
    assert expired.challenge_digest == ""
    assert expired.attempts == 0
    active.refresh_from_db()
    assert list(active.groups.all()) == [corpus_group]
    used.refresh_from_db()
    assert list(used.groups.all()) == [corpus_group]


@pytest.mark.parametrize(
    "raw_csv",
    [
        b"address\nagent@example.org\n",
        b"email,extra\nagent@example.org,foo\n",
        b"email;extra\nagent@example.org;foo\n",
        b"email;\nagent@example.org;extra\n",
        b"email;;\nagent@example.org;sneaky;\n",
        b"email;;\nagent@example.org;;extra\n",
        b"email\nnot-an-email\n",
        b"email\n",
        b"email\n\xff\xfe\n",
    ],
)
def test_csv_import_rejects_invalid_payloads(client, superuser, corpus_group, raw_csv):
    """Malformed CSV files return form errors and never persist invitations."""
    client.force_login(superuser)
    import_url = reverse("admin:core_assistantrhinvitation_import_csv")
    response = client.post(
        import_url,
        {"groups": [corpus_group.pk], "csv_file": _csv_upload(raw_csv)},
    )
    assert response.status_code == 200
    assert response.context["form"].errors
    assert "preview_token" not in response.context
    assert not AssistantRHInvitation.objects.exists()


def test_csv_import_rejects_oversized_file_and_ineligible_group(
    client, superuser, corpus_group, ineligible_group, monkeypatch
):
    """Admin CSV upload enforces size limits and eligible corpus groups."""
    client.force_login(superuser)
    import_url = reverse("admin:core_assistantrhinvitation_import_csv")

    ineligible_response = client.post(
        import_url,
        {
            "groups": [corpus_group.pk, ineligible_group.pk],
            "csv_file": _csv_upload("email\nagent@example.org\n"),
        },
    )
    assert ineligible_response.status_code == 200
    assert ineligible_response.context["form"].errors

    monkeypatch.setattr(invitations, "MAX_CSV_SIZE_BYTES", 10)
    oversized_response = client.post(
        import_url,
        {
            "groups": [corpus_group.pk],
            "csv_file": _csv_upload("email\nagent@example.org\n"),
        },
    )
    assert oversized_response.status_code == 200
    assert "csv_file" in oversized_response.context["form"].errors
    assert not AssistantRHInvitation.objects.exists()
