from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stp", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="instructor",
            name="code_enc",
            field=models.CharField(blank=True, default="", editable=False, max_length=300),
        ),
    ]
