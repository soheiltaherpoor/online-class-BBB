import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone

BUILTIN = {
    "held": dict(name="Class held", name_fa="کلاس برگزار شد", color="green", counts_as_held=True,
                 instructor_selectable=True, is_skip=False, position=10),
    "student_absent": dict(name="Class not held due to student absence", name_fa="کلاس به دلیل غیبت دانشجو برگزار نشد",
                           color="orange", counts_as_held=False, instructor_selectable=True, is_skip=False, position=20),
    "prior_notice": dict(name="Absent with prior notice", name_fa="غیبت با اطلاع قبلی", color="red",
                         counts_as_held=False, instructor_selectable=False, is_skip=True, position=30),
}


def seed_and_backfill(apps, schema_editor):
    Reason = apps.get_model("stp", "CompletionReason")
    Session = apps.get_model("stp", "Session")
    reasons = {code: Reason.objects.create(code=code, **values) for code, values in BUILTIN.items()}
    now = timezone.now()
    mapping = {"held": "held", "no_show_student": "student_absent", "skipped": "prior_notice"}
    for outcome, code in mapping.items():
        reason = reasons[code]
        Session.objects.filter(outcome=outcome, completion__isnull=True).update(
            completion=reason, completion_label=reason.name, completion_color=reason.color,
            completion_by="system", completed_at=now,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("stp", "0002_instructor_code_enc"),
    ]

    operations = [
        migrations.CreateModel(
            name="CompletionReason",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(blank=True, editable=False, max_length=30, null=True, unique=True)),
                ("name", models.CharField(max_length=80, verbose_name="Name")),
                ("name_fa", models.CharField(blank=True, max_length=80, verbose_name="Name (Persian)")),
                (
                    "color",
                    models.CharField(
                        choices=[("green", "Green"), ("orange", "Orange"), ("red", "Red"), ("gray", "Gray")],
                        default="gray", max_length=10, verbose_name="Color",
                    ),
                ),
                (
                    "counts_as_held",
                    models.BooleanField(
                        default=False, help_text="The class uses up one session of the quota.",
                        verbose_name="Counts as a held session",
                    ),
                ),
                (
                    "instructor_selectable",
                    models.BooleanField(default=True, verbose_name="The instructor can choose this status"),
                ),
                (
                    "is_skip",
                    models.BooleanField(
                        default=False,
                        help_text="Used when a coordinator cancels an upcoming class. It never uses up the quota.",
                        verbose_name="Coordinator skip (no class takes place)",
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("position", models.PositiveSmallIntegerField(default=100, verbose_name="Order")),
            ],
            options={"ordering": ["position", "pk"]},
        ),
        migrations.AddField(
            model_name="room",
            name="progress_token",
            field=models.CharField(blank=True, editable=False, max_length=32, null=True, unique=True),
        ),
        migrations.AddField(
            model_name="session",
            name="completion",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="sessions", to="stp.completionreason",
            ),
        ),
        migrations.AddField(model_name="session", name="completion_label", field=models.CharField(blank=True, max_length=120)),
        migrations.AddField(model_name="session", name="completion_color", field=models.CharField(blank=True, max_length=10)),
        migrations.AddField(model_name="session", name="completion_by", field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name="session", name="completed_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="session", name="completion_note", field=models.CharField(blank=True, max_length=200)),
        migrations.AlterField(
            model_name="session",
            name="outcome",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Pending"), ("held", "Held"), ("incomplete", "Ended too early"),
                    ("no_show_student", "Student absent"), ("no_show_instructor", "Instructor absent"),
                    ("no_show_both", "Nobody joined"), ("skipped", "Skipped"), ("cancelled", "Cancelled"),
                    ("not_held", "Not held"),
                ],
                default="", max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="sitesettings",
            name="absence_wait_minutes",
            field=models.PositiveSmallIntegerField(
                default=20,
                help_text="The instructor waits this long after the scheduled start before the class can be recorded as a student absence.",
                verbose_name="Wait for an absent student (minutes)",
            ),
        ),
        migrations.AddField(
            model_name="sitesettings",
            name="students_wait_for_instructor",
            field=models.BooleanField(
                default=True,
                help_text="When on, the student sees a waiting page and enters the class automatically once the instructor is in.",
                verbose_name="Students wait until the instructor has joined",
            ),
        ),
        migrations.RunPython(seed_and_backfill, migrations.RunPython.noop),
    ]
