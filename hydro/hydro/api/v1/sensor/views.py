from django.conf import settings
from django.db import IntegrityError, transaction
from django.contrib.auth.hashers import check_password
from django.utils import timezone
from datetime import timedelta
from rest_framework.response import Response
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.exceptions import AuthenticationFailed

from sensor.models import (
    CurrentSensorData,
    DailySensorSummary,
    Device,
    DeviceCommand,
    DeviceComponent,
    SensorDataHistory,
    WarningAlarm,
)
from .alarm_service import evaluate_alarms_for_device
from .serializer import (
    ControlDeviceListSerializer,
    DeviceCommandAcknowledgementSerializer,
    DeviceControlRequestSerializer,
    DeviceComponentSerializer,
    DeviceListSerializer, 
    SensorViewSerializer, 
    SensorDataHistorySerializer, 
    DailySensorSummarySerializer, 
    WarningAlarmSerializer
)

DEVICE_COMMAND_TIMEOUT_SECONDS = getattr(settings, "DEVICE_COMMAND_TIMEOUT_SECONDS", 300)


@transaction.atomic
def _expire_stale_commands(device):
    cutoff = timezone.now() - timedelta(seconds=DEVICE_COMMAND_TIMEOUT_SECONDS)
    stale_commands = (
        DeviceCommand.objects.select_for_update()
        .filter(
            component__device=device,
            status=DeviceCommand.Status.PENDING,
            created_at__lt=cutoff,
        )
        .select_related("component")
    )
    for command in stale_commands:
        command.status = DeviceCommand.Status.FAILED
        command.error_message = "Device acknowledgement timed out."
        command.save(update_fields=["status", "error_message"])
        if command.component.latest_command_id == command.pk:
            command.component.command_status = DeviceComponent.CommandStatus.FAILED
            command.component.save(update_fields=["command_status"])


def _device_from_api_key(request, device_id, *, operation_type=None):
    key = request.headers.get("X-Device-Key", "")
    filters = {"device_id": device_id, "is_active": True}
    if operation_type:
        filters["operation_type"] = operation_type
    device = Device.objects.filter(**filters).first()
    if not key or not device or not device.api_key_hash or not check_password(
        key, device.api_key_hash
    ):
        raise AuthenticationFailed("Invalid device credentials.")
    return device


class DeviceKeyAPIView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get_authenticate_header(self, request):
        return 'DeviceKey realm="iot"'


class CurrentSensorView(DeviceKeyAPIView):
    @transaction.atomic
    def put(self, request):
        device_id = request.data.get("device_id")
        if not device_id:
            return Response({"error": "device_id required"}, status=status.HTTP_400_BAD_REQUEST)
        device = _device_from_api_key(
            request,
            device_id,
            operation_type="MONITOR",
        )

        now = timezone.now()
        today = now.date()
        current_data, created = CurrentSensorData.objects.select_for_update().get_or_create(device=device)

        # 1. Midnight Rollover Logic
        if today > current_data.last_light_date:
            DailySensorSummary.objects.update_or_create(
                device=device, 
                date=current_data.last_light_date,
                defaults={
                    "total_light_hours": current_data.daily_light_hours,
                    "total_dli": current_data.daily_dli
                }
            )
            current_data.daily_light_hours = 0.0
            current_data.daily_dli = 0.0
            current_data.last_light_date = today

        # 2. Scientific Calculations (DLI & Photoperiod)
        elapsed_seconds = (now - current_data.updated_at).total_seconds() if not created else 0
        # Cap elapsed time for safety (max 1 hour per interval)
        elapsed_seconds = min(max(elapsed_seconds, 0), 3600)

        lux = float(request.data.get("light_intensity", current_data.light_intensity))
        ppfd = lux / 75.0
        interval_dli = (ppfd * elapsed_seconds) / 1000000.0
        
        current_data.daily_dli += interval_dli
        if lux >= 200.0:
            current_data.daily_light_hours += elapsed_seconds / 3600.0

        # 3. Update Current Metrics
        fields = [
            "temperature", "humidity", "tds", "light_intensity",
            "water_temperature", "water_level", "ph", "soil_ph", "soil_moisture", "ec",
        ]
        for field in fields:
            if field in request.data:
                setattr(current_data, field, request.data[field])
        
        current_data.save()

        # 4. History Logging - preserve every incoming reading as a new history record
        hist_data = {**request.data, "device": device.pk}
        hist_serializer = SensorDataHistorySerializer(data=hist_data)
        if hist_serializer.is_valid():
            hist_serializer.save()
        else:
            return Response({"error": hist_serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        # 5. Alarm Threshold Checks
        self._check_alarms(device, current_data)

        return Response({
            "success": True,
            "data": {
                "daily_dli": round(current_data.daily_dli, 4),
                "daily_light_hours": round(current_data.daily_light_hours, 2),
                "updated_at": current_data.updated_at
            }
        })

    def _check_alarms(self, device, data):
        evaluate_alarms_for_device(device, data)

class SensorDataView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, device_id):
        data = CurrentSensorData.objects.filter(
            device__device_id=device_id,
            device__user=request.user,
            device__operation_type='MONITOR'
        ).first()
        if not data:
            return Response({"error": "No data found for this device"}, status=404)
        return Response({"success": True, "data": SensorViewSerializer(data).data})

#Control Device
class SensorDashboardView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, device_id):
        device = Device.objects.filter(
            device_id=device_id,
            user=request.user,
            operation_type='CONTROL',
            is_active=True,
        ).first()
        if not device:
            return Response({"error": "Device not found or not registered to this user"}, status=404)

        _expire_stale_commands(device)
        serializer = ControlDeviceListSerializer(device)
        return Response({"success": True, "data": {"device": serializer.data}})


class DeviceListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        devices = Device.objects.filter(user=request.user)
        serializer = DeviceListSerializer(devices, many=True)
        return Response({"success": True, "data": serializer.data})

    def post(self, request):
        serializer = DeviceListSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                device = serializer.save(user=request.user)
        except IntegrityError:
            return Response(
                {
                    "success": False,
                    "errors": {
                        "device_id": ["A device with this ID already exists."]
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {"success": True, "data": DeviceListSerializer(device).data},
            status=status.HTTP_201_CREATED,
        )
class ControlDeviceListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        devices = Device.objects.filter(
            user=request.user,
            operation_type='CONTROL',
            is_active=True,
        )
        for device in devices:
            _expire_stale_commands(device)
        serializer = ControlDeviceListSerializer(devices, many=True)
        return Response({"success": True, "data": serializer.data})


class MonitorDeviceListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        devices = Device.objects.filter(
            user=request.user,
            operation_type="MONITOR",
            is_active=True,
        )
        serializer = DeviceListSerializer(devices, many=True)
        return Response({"success": True, "data": serializer.data})


class DeviceControlView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, device_id):
        device = Device.objects.filter(
            device_id=device_id,
            user=request.user,
            operation_type="CONTROL",
            is_active=True,
        ).first()
        if not device:
            return Response(
                {"error": "Control device not found or not registered to this user"},
                status=status.HTTP_404_NOT_FOUND,
            )

        _expire_stale_commands(device)
        serializer = DeviceControlRequestSerializer(
            data={
                **request.data,
                "idempotency_key": request.headers.get("Idempotency-Key"),
            }
        )
        serializer.is_valid(raise_exception=True)
        component_name = serializer.validated_data["component_name"]
        desired_state = serializer.validated_data["state"]
        idempotency_key = serializer.validated_data.get("idempotency_key")

        with transaction.atomic():
            component = (
                DeviceComponent.objects.select_for_update()
                .filter(device=device, component_name=component_name)
                .first()
            )
            if not component:
                return Response(
                    {"error": "Component is not configured for this device"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if idempotency_key:
                previous_command = (
                    DeviceCommand.objects.select_for_update()
                    .filter(idempotency_key=idempotency_key)
                    .select_related("component")
                    .first()
                )
                if previous_command:
                    if (
                        previous_command.component_id != component.id
                        or previous_command.state != desired_state
                    ):
                        return Response(
                            {"error": "Idempotency key was already used for another command"},
                            status=status.HTTP_409_CONFLICT,
                        )
                    response_status = (
                        status.HTTP_202_ACCEPTED
                        if previous_command.status == DeviceCommand.Status.PENDING
                        else status.HTTP_200_OK
                    )
                    return Response(
                        {
                            "command_id": previous_command.id,
                            "status": previous_command.status,
                        },
                        status=response_status,
                    )

            pending_command = (
                DeviceCommand.objects.select_for_update()
                .filter(
                    component=component,
                    status=DeviceCommand.Status.PENDING,
                )
                .order_by("-created_at", "-id")
                .first()
            )
            if pending_command and pending_command.state == desired_state:
                return Response(
                    {
                        "command_id": pending_command.id,
                        "status": pending_command.status,
                    },
                    status=status.HTTP_202_ACCEPTED,
                )
            if pending_command:
                pending_command.status = DeviceCommand.Status.FAILED
                pending_command.error_message = "Superseded by a newer command."
                pending_command.save(update_fields=["status", "error_message"])

            command = DeviceCommand.objects.create(
                component=component,
                state=desired_state,
                idempotency_key=idempotency_key,
            )
            component.desired_state = desired_state
            component.command_status = DeviceComponent.CommandStatus.PENDING
            component.command_created_at = command.created_at
            component.acknowledged_at = None
            component.latest_command = command
            component.save(
                update_fields=[
                    "desired_state",
                    "command_status",
                    "command_created_at",
                    "acknowledged_at",
                    "latest_command",
                ]
            )

        return Response(
            {"command_id": command.id, "status": command.status},
            status=status.HTTP_202_ACCEPTED,
        )


class ControlComponentStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, device_id):
        device = Device.objects.filter(
            device_id=device_id,
            user=request.user,
            operation_type="CONTROL",
            is_active=True,
        ).first()
        if not device:
            return Response(
                {"error": "Control device not found or not registered to this user"},
                status=status.HTTP_404_NOT_FOUND,
            )
        _expire_stale_commands(device)
        components = DeviceComponentSerializer(device.components.all(), many=True)
        return Response({"success": True, "data": components.data})


class PendingDeviceCommandView(DeviceKeyAPIView):
    def get(self, request, device_id):
        device = _device_from_api_key(request, device_id, operation_type="CONTROL")
        _expire_stale_commands(device)
        with transaction.atomic():
            command = (
                DeviceCommand.objects.select_for_update()
                .filter(
                    component__device=device,
                    status=DeviceCommand.Status.PENDING,
                    claimed_at__isnull=True,
                )
                .select_related("component")
                .order_by("created_at", "id")
                .first()
            )
            if not command:
                return Response(status=status.HTTP_204_NO_CONTENT)
            command.claimed_at = timezone.now()
            command.save(update_fields=["claimed_at"])
            return Response(
                {
                    "command_id": command.id,
                    "component_name": command.component.component_name,
                    "state": command.state,
                }
            )


class DeviceCommandAcknowledgementView(DeviceKeyAPIView):
    def post(self, request, device_id, command_id):
        device = _device_from_api_key(request, device_id, operation_type="CONTROL")
        _expire_stale_commands(device)
        serializer = DeviceCommandAcknowledgementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ack_status = serializer.validated_data["status"]
        reported_state = serializer.validated_data.get("reported_state")

        with transaction.atomic():
            command = (
                DeviceCommand.objects.select_for_update()
                .filter(id=command_id, component__device=device)
                .select_related("component")
                .first()
            )
            if not command:
                return Response(
                    {"error": "Command not found for this device"},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if command.status != DeviceCommand.Status.PENDING:
                if (
                    command.acknowledged_at is not None
                    and command.status == ack_status
                    and command.reported_state == reported_state
                ):
                    return Response({"success": True, "status": command.status})
                return Response(
                    {"error": "Command has already been completed"},
                    status=status.HTTP_409_CONFLICT,
                )
            if command.claimed_at is None:
                return Response(
                    {"error": "Command has not been issued to the device"},
                    status=status.HTTP_409_CONFLICT,
                )
            if (
                ack_status == DeviceCommand.Status.SUCCESS
                and reported_state != command.state
            ):
                return Response(
                    {"error": "Reported state does not match the requested state"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            now = timezone.now()
            command.status = ack_status
            command.reported_state = reported_state
            command.acknowledged_at = now
            command.error_message = serializer.validated_data.get("error_message", "")
            command.save(
                update_fields=[
                    "status",
                    "reported_state",
                    "acknowledged_at",
                    "error_message",
                ]
            )

            component = command.component
            if reported_state:
                component.reported_state = reported_state
            if component.latest_command_id == command.pk:
                component.command_status = ack_status
                component.acknowledged_at = now
            component.save(
                update_fields=[
                    "reported_state",
                    "command_status",
                    "acknowledged_at",
                ]
            )

        return Response({"success": True, "status": command.status})


class HomeView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        devices = Device.objects.filter(user=request.user)
        res = []
        for d in devices:
            live = getattr(d, 'current_sensor', None)
            item = DeviceListSerializer(d).data
            item['live'] = SensorViewSerializer(live).data if live else None
            res.append(item)
        return Response({"success": True, "data": {"devices": res}})

class SensorHistoryView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, device_id):
        hours = int(request.query_params.get("hours", 24))
        cutoff = timezone.now() - timedelta(hours=hours)
        history = SensorDataHistory.objects.filter(
            device__device_id=device_id,
            device__user=request.user,
            timestamp__gte=cutoff
        ).order_by('timestamp')
        return Response({"success": True, "data": SensorDataHistorySerializer(history, many=True).data})

class DailySummaryView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, device_id):
        summaries = DailySensorSummary.objects.filter(
            device__device_id=device_id,
            device__user=request.user
        ).order_by('-date')[:30]
        return Response({"success": True, "data": DailySensorSummarySerializer(summaries, many=True).data})

class WarningAlarmListView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, device_id=None):
        filters = {"device__user": request.user, "is_resolved": False}
        if device_id:
            filters["device__device_id"] = device_id
            
        alarms = WarningAlarm.objects.filter(**filters)
        return Response({"success": True, "data": WarningAlarmSerializer(alarms, many=True).data})
