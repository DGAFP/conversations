"""Preview or import a CSV of Assistant RH ProConnect invitations."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from core.authentication.invitations import (
    CSVImportError,
    eligible_groups,
    import_invitations,
    invitation_status,
    parse_invitation_csv,
)


class Command(BaseCommand):
    """Import invitations for one or more corpus groups, previewing by default."""

    help = "Preview (default) or import email invitations for Assistant RH corpus groups."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument(
            "--group",
            action="append",
            required=True,
            help="Exact name of an eligible Django group (repeatable)",
        )
        parser.add_argument("--apply", action="store_true", help="Persist new invitations")
        parser.add_argument(
            "--renew-expired", action="store_true", help="Renew expired, unused invitations"
        )

    @staticmethod
    def read_emails(path):
        """Validate all CSV rows and collect their line numbers by normalized address."""
        try:
            with open(path, encoding="utf-8-sig", newline="") as source:
                return parse_invitation_csv(source)
        except CSVImportError as exc:
            raise CommandError(str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise CommandError(f"Could not read CSV: {exc}") from exc

    def handle(self, *args, **options):
        emails = self.read_emails(options["csv_path"])
        raw_groups = options["group"]
        group_names = [raw_groups] if isinstance(raw_groups, str) else list(raw_groups)
        unique_names = list(dict.fromkeys(group_names))
        matched_groups = list(eligible_groups().filter(name__in=unique_names))
        if not unique_names or len(matched_groups) != len(unique_names):
            raise CommandError("Select a group with RH corpus grants and no Django permissions.")

        try:
            entries, _counts = import_invitations(
                emails,
                [group.pk for group in matched_groups],
                apply=options["apply"],
                renew_expired=options["renew_expired"],
                status_fn=invitation_status,
            )
        except ValidationError as exc:
            raise CommandError(exc.message) from exc

        for entry in entries:
            self.stdout.write(f"Line {entry['line']}: {entry['status']}")
