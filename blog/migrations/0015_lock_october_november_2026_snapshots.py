from datetime import date
from decimal import Decimal

from django.db import migrations


def lock_month_end_snapshots(apps, schema_editor):
    snapshots = apps.get_model('blog', 'PortfolioSnapshot').objects.using(
        schema_editor.connection.alias
    )
    closes = (
        (date(2026, 10, 31), '14711.58', '20196.64', '26110.00'),
        (date(2026, 11, 30), '14114.35', '14762.64', '21192.48'),
    )
    for close_date, cash, stocks, bitcoin in closes:
        snapshots.update_or_create(
            snapshot_date=close_date,
            defaults={
                'cash_chf': Decimal(cash),
                'stocks_chf': Decimal(stocks),
                'bitcoin_chf': Decimal(bitcoin),
                'locked': True,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('blog', '0014_lock_september_2026_snapshot'),
    ]

    operations = [
        migrations.RunPython(lock_month_end_snapshots, migrations.RunPython.noop),
    ]
