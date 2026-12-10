from django.db import models


class Client(models.Model):
    # Identity is (clinic_id, source_id): source ids are only unique per clinic.
    clinic_id = models.CharField(max_length=255)  # format unknown: same room as source_id
    source_id = models.CharField(max_length=255)
    first_name = models.CharField(max_length=255)
    last_name = models.CharField(max_length=255)
    email = models.EmailField(null=True, blank=True)  # "" is stored as NULL
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # The DB constraint is the real idempotency guarantee: app-level
        # checks can race, a unique index cannot.
        constraints = [
            models.UniqueConstraint(
                fields=["clinic_id", "source_id"], name="uniq_client_per_clinic"
            )
        ]


class Patient(models.Model):
    clinic_id = models.CharField(max_length=255)  # format unknown: same room as source_id
    source_id = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    species = models.CharField(max_length=100)
    date_of_birth = models.DateField(null=True, blank=True)
    owner = models.ForeignKey(
        Client, on_delete=models.PROTECT, related_name="patients"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["clinic_id", "source_id"], name="uniq_patient_per_clinic"
            )
        ]
