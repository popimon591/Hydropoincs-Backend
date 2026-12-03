from rest_framework import serializers
from sensor.models import (
    CurrentSensorData,
    DailySensorSummary,
    Device,
    DeviceCommand,
    DeviceComponent,
    SensorDataHistory,
    WarningAlarm,
)

class DeviceListSerializer(serializers.ModelSerializer):
    operation_type = serializers.ChoiceField(
        choices=Device._meta.get_field("operation_type").choices,
        required=True,
    )

    class Meta:
        model = Device
        fields = [
            'id', 'device_id', 'device_name', 'location', 'type',
            'operation_type', 'created_at',
        ]

class SensorViewSerializer(serializers.ModelSerializer):
    class Meta:
        model = CurrentSensorData
        fields = [
            "temperature", "humidity", "tds", "light_intensity",
            "daily_light_hours", "daily_dli", "updated_at",
            "water_temperature", "water_level", "ph", "soil_ph", "soil_moisture", "ec"
        ]

class SensorDataHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = SensorDataHistory
        fields = "__all__"

class DailySensorSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = DailySensorSummary
        fields = ["date", "total_light_hours", "total_dli"]

class WarningAlarmSerializer(serializers.ModelSerializer):
    at = serializers.DateTimeField(source="created_at", format="%Y-%m-%dT%H:%M:%SZ")
    device_name = serializers.CharField(source="device.device_name", read_only=True)

    class Meta:
        model = WarningAlarm
        fields = ["id", "parameter", "value", "level", "message", "is_resolved", "at", "device_name"]

class ControlDeviceListSerializer(serializers.ModelSerializer):
    components = serializers.SerializerMethodField()

    class Meta:
        model = Device
        fields = [
            'id', 'device_id', 'device_name', 'location', 'type',
            'operation_type', 'is_active', 'created_at', 'components',
        ]

    def get_components(self, device):
        return DeviceComponentSerializer(device.components.all(), many=True).data


class DeviceComponentSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeviceComponent
        fields = [
            'id', 'component_name', 'desired_state', 'reported_state',
            'command_status', 'command_created_at', 'acknowledged_at',
        ]
        read_only_fields = fields


class DeviceControlRequestSerializer(serializers.Serializer):
    component_name = serializers.RegexField(r'^[a-zA-Z0-9_-]{1,100}$')
    state = serializers.ChoiceField(choices=DeviceComponent.State.choices)
    idempotency_key = serializers.UUIDField(required=False, allow_null=True)


class DeviceCommandAcknowledgementSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[
            (DeviceCommand.Status.SUCCESS, DeviceCommand.Status.SUCCESS),
            (DeviceCommand.Status.FAILED, DeviceCommand.Status.FAILED),
        ]
    )
    reported_state = serializers.ChoiceField(
        choices=DeviceCommand.State.choices,
        required=False,
        allow_null=True,
    )
    error_message = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=1000,
    )

    def validate(self, attrs):
        if attrs['status'] == DeviceCommand.Status.SUCCESS and not attrs.get('reported_state'):
            raise serializers.ValidationError(
                {'reported_state': 'This field is required for a successful command.'}
            )
        return attrs