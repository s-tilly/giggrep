# Generated for GigGrep venue directory metadata and starred events

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("giggrep", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="event",
            name="starred",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="source",
            name="address",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="source",
            name="website_url",
            field=models.URLField(
                blank=True,
                max_length=500,
                validators=[django.core.validators.URLValidator(schemes=["http", "https"])],
            ),
        ),
        migrations.AddField(
            model_name="source",
            name="zone",
            field=models.CharField(
                blank=True,
                choices=[
                    ("ouest", "Ouest parisien"),
                    ("paris_jazz", "Paris — Clubs Jazz"),
                    ("paris_salles", "Paris — Salles de concerts"),
                    ("agregateur", "Agrégateurs"),
                ],
                default="paris_salles",
                max_length=30,
            ),
        ),
    ]
