"""Email confirmation for CSV invitations, after verified RH OIDC authentication."""

import csv
import itertools
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.mail import get_connection, send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.functions import Lower
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from core.mail import ScalewayTEMError
from core.models import AssistantRHInvitation, User

logger = logging.getLogger(__name__)

SESSION_KEY = "assistant_rh_invitation"
CHALLENGE_LIFETIME = timedelta(minutes=10)
INVITATION_LIFETIME = timedelta(days=30)
SEND_RETRY_DELAY = timedelta(minutes=1)
MAX_ATTEMPTS = 5
MAX_CSV_SIZE_BYTES = 1024 * 1024
MAX_CSV_ROWS = 2_000
_QUERY_BATCH_SIZE = 500

STATUS_SUMMARY_KEYS = {
    "would import": "imported",
    "imported": "imported",
    "would renew expired invitation": "renewed",
    "renewed expired invitation": "renewed",
    "existing invitation": "existing",
    "used invitation": "used",
    "expired invitation (use --renew-expired)": "expired",
    "existing account, manual review": "manual_review",
}


class CSVImportError(ValueError):
    """Raised when an uploaded or local invitation CSV cannot be parsed."""


class InvitationRequired(Exception):
    """Carry verified profile claims to the callback without starting a login."""

    def __init__(self, claims):
        super().__init__()
        self.claims = claims


def enabled():
    """Require RH OIDC, invitations, and a configured issuer."""
    return (
        settings.ASSISTANT_RH_ENABLED
        and settings.ASSISTANT_RH_OIDC_ENABLED
        and settings.ASSISTANT_RH_INVITATIONS_ENABLED
        and bool(settings.OIDC_OP_URL)
    )


def normalize_email(value):
    """Validate and normalize the same way at import and redemption."""
    if not isinstance(value, str):
        raise ValidationError("Invalid email.")
    email = value.strip().lower()
    if len(email) > 254:
        raise ValidationError("Invalid email.")
    validate_email(email)
    return email


def has_account(email, sub=None):
    """Keep existing local and OIDC accounts on the manual admission path."""
    query = Q(email__iexact=email) | Q(admin_email__iexact=email)
    if sub:
        query |= Q(sub=sub)
    return User.objects.filter(query).exists()


def eligible_groups():
    """Use corpus groups that grant no Django model permissions."""
    return Group.objects.filter(
        assistant_rh_grants__isnull=False, permissions__isnull=True
    ).distinct()


def eligible_groups_with_grants():
    """Return ordered eligible groups with prefetched corpus grants."""
    return eligible_groups().prefetch_related("assistant_rh_grants").order_by("name")


def format_group_with_grants(group):
    """Format a group name with its granted RH corpus labels."""
    ministries = sorted({grant.get_ministry_display() for grant in group.assistant_rh_grants.all()})
    if not ministries:
        return group.name
    return f"{group.name} ({', '.join(ministries)})"


def validate_eligible_group_ids(group_ids):
    """Validate and return ordered eligible groups for non-empty group PKs."""
    unique_ids = list(dict.fromkeys(group_ids))
    if not unique_ids:
        raise ValidationError(
            "Select at least one group with RH corpus grants and no Django permissions."
        )
    groups = list(eligible_groups().filter(pk__in=unique_ids).order_by("name"))
    if len(groups) != len(unique_ids):
        raise ValidationError("Select groups with RH corpus grants and no Django permissions.")
    return groups


def _eligible_invitation_group_ids(invitation):
    """Return assigned group PKs if every assigned group is eligible."""
    if invitation is None:
        return []
    group_ids = list(invitation.groups.values_list("pk", flat=True))
    if not group_ids:
        return []
    if eligible_groups().filter(pk__in=group_ids).count() != len(group_ids):
        return []
    return group_ids


def existing_account_emails(emails):
    """Return the subset of normalized emails already linked to a User account."""
    normalized = sorted({email.strip().lower() for email in emails if isinstance(email, str)})
    matched = set()
    for start_idx in range(0, len(normalized), _QUERY_BATCH_SIZE):
        batch = normalized[start_idx : start_idx + _QUERY_BATCH_SIZE]
        batch_set = set(batch)
        rows = (
            User.objects.annotate(
                lower_email=Lower("email"),
                lower_admin_email=Lower("admin_email"),
            )
            .filter(Q(lower_email__in=batch) | Q(lower_admin_email__in=batch))
            .values_list("lower_email", "lower_admin_email")
        )
        for user_email, admin_email in rows:
            if user_email in batch_set:
                matched.add(user_email)
            if admin_email in batch_set:
                matched.add(admin_email)
    return matched


def _is_valid_csv_header(header, *, allow_semicolon, delimiter):
    """Accept a single email column or Excel semicolon export with trailing empty columns."""
    if header == ["email"]:
        return True
    return (
        allow_semicolon
        and delimiter == ";"
        and bool(header)
        and header[0] == "email"
        and all(cell == "" for cell in header[1:])
    )


def parse_invitation_csv(source, *, allow_semicolon=False, max_rows=None):
    """Validate all CSV rows and collect their line numbers by normalized address."""
    emails = {}
    first_line = source.readline()
    delimiter = ";" if allow_semicolon and ";" in first_line and "," not in first_line else ","
    try:
        reader = csv.reader(itertools.chain([first_line], source), delimiter=delimiter, strict=True)
        header = next(reader, None)
        if not _is_valid_csv_header(header, allow_semicolon=allow_semicolon, delimiter=delimiter):
            raise CSVImportError("Expected a CSV with a single column named email.")
        count = 0
        for row in reader:
            if not row:
                continue
            count += 1
            if max_rows is not None and count > max_rows:
                raise CSVImportError(f"Too many rows (maximum {max_rows}).")
            line = reader.line_num
            if len(row) > len(header) or any(cell.strip() for cell in row[1:]):
                raise CSVImportError(f"Unexpected column on line {line}.")
            try:
                email = normalize_email(row[0])
            except ValidationError as exc:
                raise CSVImportError(f"Invalid email on line {line}.") from exc
            emails.setdefault(email, []).append(line)
    except csv.Error as exc:
        raise CSVImportError(f"Could not read CSV: {exc}") from exc
    return emails


def renew_expired_invitation(invitation, *, groups=None, now=None):
    """Reset expiration and pending challenge state on an expired, unused invitation."""
    current_time = now or timezone.now()
    invitation.expires_at = current_time + INVITATION_LIFETIME
    invitation.challenge_expires_at = None
    invitation.challenge_digest = ""
    invitation.attempts = 0
    invitation.save(
        update_fields=[
            "expires_at",
            "challenge_expires_at",
            "challenge_digest",
            "attempts",
            "updated_at",
        ]
    )
    if groups is not None:
        invitation.groups.set(groups)


def _existing_invitation_outcome(invitation, *, now, apply, renew_expired, groups):
    """Resolve the outcome for an already existing invitation row."""
    if invitation.accepted_at is not None:
        return "used invitation"
    if invitation.expires_at > now:
        return "existing invitation"
    if not renew_expired:
        return "expired invitation (use --renew-expired)"
    if apply:
        renew_expired_invitation(invitation, groups=groups, now=now)
    return "renewed expired invitation" if apply else "would renew expired invitation"


def _apply_invitation(email, groups, *, now, renew_expired):
    """Create or conditionally renew a single invitation under row lock."""
    expires_at = now + INVITATION_LIFETIME
    invitation, created = AssistantRHInvitation.objects.select_for_update().get_or_create(
        email=email, defaults={"expires_at": expires_at}
    )
    if created:
        invitation.groups.set(groups)
        return "imported"
    return _existing_invitation_outcome(
        invitation, now=now, apply=True, renew_expired=renew_expired, groups=groups
    )


def invitation_status(email, groups, *, now, apply, renew_expired):
    """Report the row outcome and persist an authorized creation or renewal."""
    if has_account(email):
        return "existing account, manual review"

    if apply:
        return _apply_invitation(email, groups, now=now, renew_expired=renew_expired)

    invitation = AssistantRHInvitation.objects.filter(email=email).first()
    if invitation is None:
        return "would import"
    return _existing_invitation_outcome(
        invitation, now=now, apply=False, renew_expired=renew_expired, groups=groups
    )


def _preview_statuses(sorted_emails, groups, *, now, renew_expired):
    """Compute preview statuses using batched lookups to avoid N+1 queries."""
    existing_by_email = {}
    for start_idx in range(0, len(sorted_emails), _QUERY_BATCH_SIZE):
        batch = sorted_emails[start_idx : start_idx + _QUERY_BATCH_SIZE]
        for inv in AssistantRHInvitation.objects.filter(email__in=batch):
            existing_by_email[inv.email] = inv

    statuses = {}
    for email in sorted_emails:
        inv = existing_by_email.get(email)
        if inv is None:
            statuses[email] = "would import"
        else:
            statuses[email] = _existing_invitation_outcome(
                inv, now=now, apply=False, renew_expired=renew_expired, groups=groups
            )
    return statuses


def import_invitations(emails, group_ids, *, apply, renew_expired, status_fn=invitation_status):
    """Preview or persist invitations atomically in deterministic address order."""
    with transaction.atomic():
        groups = validate_eligible_group_ids(group_ids)
        now = timezone.now()
        sorted_emails = sorted(emails)
        if status_fn is invitation_status:
            accounts = existing_account_emails(sorted_emails)
            pending_emails = [email for email in sorted_emails if email not in accounts]
            statuses = dict.fromkeys(accounts, "existing account, manual review")
            if apply:
                # Every import acquires row locks in the same order, regardless of CSV order.
                for email in pending_emails:
                    statuses[email] = _apply_invitation(
                        email, groups, now=now, renew_expired=renew_expired
                    )
            else:
                statuses.update(
                    _preview_statuses(pending_emails, groups, now=now, renew_expired=renew_expired)
                )
        else:
            # Every import acquires row locks in the same order, regardless of CSV order.
            statuses = {
                email: status_fn(
                    email,
                    groups,
                    now=now,
                    apply=apply,
                    renew_expired=renew_expired,
                )
                for email in sorted_emails
            }

    counts = {
        "imported": 0,
        "renewed": 0,
        "existing": 0,
        "used": 0,
        "expired": 0,
        "manual_review": 0,
        "duplicates": 0,
        "total_rows": 0,
    }
    entries = []
    for email, lines in emails.items():
        status = statuses[email]
        summary_key = STATUS_SUMMARY_KEYS.get(status)
        if summary_key:
            counts[summary_key] += 1
        entries.append({"line": lines[0], "email": email, "status": status})
        counts["total_rows"] += 1
        for line in lines[1:]:
            counts["duplicates"] += 1
            counts["total_rows"] += 1
            entries.append(
                {
                    "line": line,
                    "email": email,
                    "status": f"duplicate of line {lines[0]}",
                }
            )
    entries.sort(key=lambda entry: entry["line"])
    return entries, counts


def _digest(challenge_id, code):
    return salted_hmac(
        "assistant-rh.invitation", f"{challenge_id}:{code}", algorithm="sha256"
    ).hexdigest()


def _available(invitation, claims, now, *, group_ids=None):
    resolved_ids = _eligible_invitation_group_ids(invitation) if group_ids is None else group_ids
    return (
        invitation is not None
        and invitation.accepted_at is None
        and invitation.expires_at > now
        and bool(resolved_ids)
        and not has_account(invitation.email, claims["sub"])
    )


def start(request, claims):
    """Reserve one challenge per address per lifetime, then send its code."""
    now = timezone.now()
    pending = request.session.pop(SESSION_KEY, None)
    with transaction.atomic():
        invitation = (
            AssistantRHInvitation.objects.select_for_update().filter(email=claims["email"]).first()
        )
        if not _available(invitation, claims, now):
            return False
        if invitation.challenge_expires_at and invitation.challenge_expires_at > now:
            if (
                pending
                and pending["invitation"] == str(invitation.pk)
                and pending["issuer"] == settings.OIDC_OP_URL
                and pending["expires_at"] == invitation.challenge_expires_at.isoformat()
                and pending["claims"]["sub"] == claims["sub"]
            ):
                request.session[SESSION_KEY] = pending
                return True
            return False

        code = secrets.token_hex(6)
        challenge_id = secrets.token_hex(32)
        invitation.challenge_expires_at = now + CHALLENGE_LIFETIME
        invitation.challenge_digest = _digest(challenge_id, code)
        invitation.attempts = 0
        invitation.save(update_fields=["challenge_expires_at", "challenge_digest", "attempts"])

    context = {"code": code}
    text_body = render_to_string("assistant_rh/emails/invitation_code.txt", context)
    html_body = render_to_string("assistant_rh/emails/invitation_code.html", context)

    try:
        sent = send_mail(
            "Votre code d’activation — L’Assistant RH",
            text_body,
            settings.EMAIL_FROM,
            [invitation.email],
            connection=get_connection(timeout=10),
            html_message=html_body,
        )
    except OSError, ScalewayTEMError:
        sent = 0
    if sent != 1:
        logger.warning("Assistant RH invitation email could not be sent (%s)", invitation.pk)
        AssistantRHInvitation.objects.filter(
            pk=invitation.pk, challenge_digest=invitation.challenge_digest
        ).update(challenge_digest="", challenge_expires_at=timezone.now() + SEND_RETRY_DELAY)
        return False

    request.session[SESSION_KEY] = {
        "invitation": str(invitation.pk),
        "issuer": settings.OIDC_OP_URL,
        "challenge_id": challenge_id,
        "expires_at": invitation.challenge_expires_at.isoformat(),
        "claims": claims,
    }
    return True


def confirm(pending, code, create_user):
    """Consume the invitation exactly once, and only together with account creation."""
    if pending["issuer"] != settings.OIDC_OP_URL:
        return False

    claims = pending["claims"]
    try:
        with transaction.atomic():
            invitation = (
                AssistantRHInvitation.objects.select_for_update()
                .filter(pk=pending["invitation"], email=claims["email"])
                .first()
            )
            now = timezone.now()
            group_ids = _eligible_invitation_group_ids(invitation)
            if not _available(invitation, claims, now, group_ids=group_ids):
                return False
            if (
                not invitation.challenge_expires_at
                or invitation.challenge_expires_at <= now
                or pending["expires_at"] != invitation.challenge_expires_at.isoformat()
                or invitation.attempts >= MAX_ATTEMPTS
                or not invitation.challenge_digest
            ):
                return False
            if not constant_time_compare(
                invitation.challenge_digest, _digest(pending["challenge_id"], code)
            ):
                invitation.attempts += 1
                invitation.save(update_fields=["attempts"])
                return False

            user = create_user({**claims, "assistant_rh_admitted": True})
            user.groups.add(*group_ids)
            invitation.accepted_at = now
            invitation.challenge_digest = ""
            invitation.save(update_fields=["accepted_at", "challenge_digest"])
    except IntegrityError:
        if has_account(claims["email"], claims["sub"]):
            return False
        raise
    return True
