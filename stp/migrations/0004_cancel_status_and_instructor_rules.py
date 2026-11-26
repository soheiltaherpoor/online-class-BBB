from django.db import migrations, models

CANCELLED = dict(name="Class cancelled", name_fa="کلاس لغو شد", color="gray", counts_as_held=False,
                 instructor_selectable=False, is_skip=True, position=40)


def forwards(apps, schema_editor):
    Reason = apps.get_model("stp", "CompletionReason")
    Reason.objects.get_or_create(code="cancelled", defaults=CANCELLED)
    # The 20-minute rule is now an opt-in setting: existing sites start with it off (instructor decides).
    apps.get_model("stp", "SiteSettings").objects.update(absence_wait_minutes=0)


class Migration(migrations.Migration):

    dependencies = [("stp", "0003_completion_reasons")]

    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="strict_status_rules",
            field=models.BooleanField(
                default=False,
                help_text="Off = the instructor's choice is final. On = a class can only be recorded as held if both people joined for at "
                          "least the minimum minutes, and as a student absence only if the student never joined.",
                verbose_name="Check the instructor's final status against the facts",
            ),
        ),
        migrations.AlterField(
            model_name="sitesettings",
            name="absence_wait_minutes",
            field=models.PositiveSmallIntegerField(
                default=0,
                help_text="0 = the instructor decides: a class can be closed as a student absence at any time and nothing is recorded automatically. "
                          "Above 0: an absence can only be recorded this long after the scheduled start, and a class the instructor "
                          "closed without choosing is recorded as a student absence automatically once the time has passed.",
                verbose_name="Wait for an absent student (minutes)",
            ),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
