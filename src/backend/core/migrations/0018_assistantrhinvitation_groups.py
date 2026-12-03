"""Migrate AssistantRHInvitation from a single group FK to a ManyToManyField."""

from django.db import migrations, models


def copy_group_to_groups(apps, _schema_editor):
    """Copy each invitation's legacy group foreign key into the new M2M relation."""
    invitation_model = apps.get_model("core", "AssistantRHInvitation")
    for invitation in invitation_model.objects.exclude(group_id__isnull=True).iterator():
        invitation.groups.add(invitation.group_id)


def copy_groups_to_group(apps, _schema_editor):
    """Restore a single group foreign key from the first assigned group on rollback."""
    invitation_model = apps.get_model("core", "AssistantRHInvitation")
    for invitation in invitation_model.objects.all().iterator():
        first_group_id = invitation.groups.order_by("pk").values_list("pk", flat=True).first()
        if first_group_id is not None:
            invitation.group_id = first_group_id
            invitation.save(update_fields=["group"])


class Migration(migrations.Migration):
    """Move AssistantRHInvitation.group to AssistantRHInvitation.groups safely."""

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("core", "0017_assistantrhinvitation"),
    ]

    operations = [
        migrations.AddField(
            model_name="assistantrhinvitation",
            name="groups",
            field=models.ManyToManyField(
                related_name="assistant_rh_invitations",
                to="auth.group",
            ),
        ),
        migrations.RunPython(copy_group_to_groups, copy_groups_to_group),
        migrations.RemoveField(
            model_name="assistantrhinvitation",
            name="group",
        ),
    ]
