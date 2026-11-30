from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("stp", "0006_auto_absence_minutes")]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="role",
            field=models.CharField(
                choices=[("admin", "Administrator"), ("coordinator", "Coordinator"), ("viewer", "Viewer (read-only)")],
                default="coordinator",
                max_length=20,
                verbose_name="Role",
            ),
        ),
    ]
