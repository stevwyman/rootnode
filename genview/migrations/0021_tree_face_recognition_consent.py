from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("genview", "0020_mediaobject_places_and_name_labels")]

    operations = [
        migrations.AddField(
            model_name="tree",
            name="face_recognition_consent",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Bestätigung durch die Baumverwaltung, dass die Verarbeitung und "
                    "Speicherung biometrischer Gesichtsvektoren für diesen Baum zulässig ist."
                ),
                verbose_name="Einwilligung Gesichtserkennung",
            ),
        ),
    ]
