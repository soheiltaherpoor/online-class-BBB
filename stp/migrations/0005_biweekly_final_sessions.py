from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("stp", "0004_cancel_status_and_instructor_rules")]

    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="biweekly_final_sessions",
            field=models.PositiveSmallIntegerField(
                default=0,
                help_text="0 = off. With 3, a 20-session course runs weekly for sessions 1-17 and every other week for sessions 18-20. "
                          "Applies to weekly classes; it counts the sessions still to be held, so extra sessions and corrections move it.",
                verbose_name="Final sessions scheduled every other week",
            ),
        ),
    ]
