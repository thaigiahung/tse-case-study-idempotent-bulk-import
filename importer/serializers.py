from rest_framework import serializers

# Plain Serializers, NOT ModelSerializers: a ModelSerializer would add a
# unique-together validator that rejects every legitimate resend.
# Optional fields default to None, so an omitted key, null and "" all
# validate to the same value and compare equal on resend.
# DRF CharFields trim whitespace and reject blanks by default.


class RecordSerializer(serializers.Serializer):
    clinic_id = serializers.CharField(max_length=255)  # opaque id, format unknown (A2)
    source_id = serializers.CharField(max_length=255)


class ClientSerializer(RecordSerializer):
    first_name = serializers.CharField(max_length=255)
    last_name = serializers.CharField(max_length=255)
    email = serializers.EmailField(
        required=False, default=None, allow_null=True, allow_blank=True,
        max_length=254
    )

    def validate_email(self, value):
        # Needed: allow_blank=True lets "" through as "" (default=None only covers an
        # omitted key). Map it to None so "", null and omitted compare equal on resend.
        return value or None


class BlankableDateField(serializers.DateField):
    def to_internal_value(self, value):
        # "" means no date (legacy exports contain empty strings); store/compare as None.
        if value == "":
            return None
        return super().to_internal_value(value)


class PatientSerializer(RecordSerializer):
    name = serializers.CharField(max_length=255)
    species = serializers.CharField(max_length=100)
    date_of_birth = BlankableDateField(required=False, default=None, allow_null=True)
    owner_source_id = serializers.CharField(max_length=255)
