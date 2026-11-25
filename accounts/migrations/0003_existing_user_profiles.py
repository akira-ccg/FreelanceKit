from django.db import migrations


def create_existing_profiles(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Profile = apps.get_model("accounts", "FreelancerProfile")
    alias = schema_editor.connection.alias
    for user_id in User.objects.using(alias).values_list("pk", flat=True).iterator():
        Profile.objects.using(alias).get_or_create(user_id=user_id)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_freelancerprofile")]
    operations = [migrations.RunPython(create_existing_profiles, migrations.RunPython.noop)]
