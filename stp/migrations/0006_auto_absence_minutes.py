from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("stp", "0005_biweekly_final_sessions")]

    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="auto_absence_minutes",
            field=models.PositiveSmallIntegerField(
                default=20,
                help_text="If the instructor leaves without choosing a final status and the student never joined, the class is recorded as "
                          "a student absence (orange) once this many minutes have passed since the scheduled start. 0 = never automatic.",
                verbose_name="Record a student absence automatically after (minutes)",
            ),
        ),
        migrations.AlterField(
            model_name="sitesettings",
            name="absence_wait_minutes",
            field=models.PositiveSmallIntegerField(
                default=0,
                help_text="0 = the instructor can record a student absence at any time. Above 0: not before this many minutes after the scheduled start.",
                verbose_name="Earliest minute to record a student absence",
            ),
        ),
    ]
