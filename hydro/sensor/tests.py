from django.test import TestCase
from django.urls import reverse
from django.contrib.auth.hashers import make_password
from rest_framework import status
from rest_framework.test import APIClient

from sensor.models import CurrentSensorData, Device, DeviceCommand, DeviceComponent, WarningAlarm
from user.models import CustomUser


class WarningAlarmLogicTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone="+1234567890",
            full_name="Test User",
            password="testpass123",
        )
        self.device = Device.objects.create(
            user=self.user,
            device_id="device-001",
            device_name="Greenhouse A",
            location="Room 1",
        )

    def test_alarm_is_created_updated_and_resolved(self):
        data, _ = CurrentSensorData.objects.update_or_create(
            device=self.device,
            defaults={
                "temperature": 35,
                "humidity": 60,
                "tds": 700,
                "light_intensity": 900,
            },
        )

        from hydro.api.v1.sensor.views import CurrentSensorView

        CurrentSensorView()._check_alarms(self.device, data)

        self.assertEqual(WarningAlarm.objects.filter(device=self.device, parameter="Temperature").count(), 1)
        alarm = WarningAlarm.objects.get(device=self.device, parameter="Temperature")
        self.assertFalse(alarm.is_resolved)
        self.assertEqual(alarm.level, WarningAlarm.Level.MAX)

        data.temperature = 29
        CurrentSensorView()._check_alarms(self.device, data)

        self.assertEqual(
            WarningAlarm.objects.filter(device=self.device, parameter="Temperature").count(),
            1,
        )
        alarm.refresh_from_db()
        self.assertTrue(alarm.is_resolved)

    def test_low_alarm_is_created_updated_and_resolved(self):
        # Fixed THRESHOLDS: temperature = [min=10, warn=30, max=35]
        data, _ = CurrentSensorData.objects.update_or_create(
            device=self.device,
            defaults={
                "temperature": 5,  # <= min(10) -> LOW
                "humidity": 60,
                "tds": 700,
                "light_intensity": 900,
            },
        )

        from hydro.api.v1.sensor.views import CurrentSensorView

        # INSERT: LOW alarm created -> is_resolved must be False
        CurrentSensorView()._check_alarms(self.device, data)

        alarm = WarningAlarm.objects.get(device=self.device, parameter="Temperature")
        self.assertFalse(alarm.is_resolved)
        self.assertEqual(alarm.level, WarningAlarm.Level.MIN)

        # UPDATE: still LOW (<= min) -> same alarm updated, is_resolved must stay False
        data.temperature = 8
        CurrentSensorView()._check_alarms(self.device, data)

        self.assertEqual(
            WarningAlarm.objects.filter(device=self.device, parameter="Temperature").count(),
            1,
        )
        alarm.refresh_from_db()
        self.assertFalse(alarm.is_resolved)
        self.assertEqual(alarm.value, 8)

        # NORMAL: value back in optimal range -> existing alarm resolved (is_resolved=True), not deleted
        data.temperature = 20
        CurrentSensorView()._check_alarms(self.device, data)

        alarm.refresh_from_db()
        self.assertTrue(alarm.is_resolved)
        self.assertEqual(WarningAlarm.objects.filter(device=self.device, parameter="Temperature").count(), 1)

    def test_history_keeps_every_reading(self):
        from sensor.models import SensorDataHistory

        readings = [
            {"temperature": 30.0, "humidity": 60.0, "tds": 500.0, "light_intensity": 800.0},
            {"temperature": 31.0, "humidity": 61.0, "tds": 530.0, "light_intensity": 820.0},
            {"temperature": 32.0, "humidity": 62.0, "tds": 540.0, "light_intensity": 850.0},
        ]

        for payload in readings:
            CurrentSensorData.objects.update_or_create(
                device=self.device,
                defaults={**payload},
            )
            SensorDataHistory.objects.create(device=self.device, **payload)

        self.assertEqual(SensorDataHistory.objects.filter(device=self.device).count(), 3)


class CurrentSensorDataDeviceSignalTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone="+1234567891",
            full_name="Signal Test User",
            password="testpass123",
        )

    def test_current_sensor_data_created_when_device_added(self):
        device = Device.objects.create(
            user=self.user,
            device_id="device-signal-001",
            device_name="Greenhouse Signal",
            location="Room 2",
        )

        self.assertEqual(CurrentSensorData.objects.filter(device=device).count(), 1)
        current = CurrentSensorData.objects.get(device=device)
        self.assertEqual(current.temperature, 0.0)

    def test_existing_device_reading_updates_same_row_not_duplicate(self):
        device = Device.objects.create(
            user=self.user,
            device_id="device-signal-002",
            device_name="Greenhouse Signal 2",
            location="Room 3",
        )

        CurrentSensorData.objects.update_or_create(
            device=device,
            defaults={"temperature": 22.5, "humidity": 55.0, "tds": 400.0, "light_intensity": 600.0},
        )
        CurrentSensorData.objects.update_or_create(
            device=device,
            defaults={"temperature": 23.5},
        )

        self.assertEqual(CurrentSensorData.objects.filter(device=device).count(), 1)
        current = CurrentSensorData.objects.get(device=device)
        self.assertEqual(current.temperature, 23.5)


class DeviceListApiTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone="+1234567892",
            full_name="Device API User",
            password="test-password",
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = reverse("user-device-list")

    def test_authenticated_user_can_create_owned_device(self):
        response = self.client.post(
            self.url,
            {
                "device_id": "garden-sensor-01",
                "device_name": "Garden Sensor",
                "location": "North bed",
                "operation_type": "MONITOR",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        device = Device.objects.get(device_id="garden-sensor-01")
        self.assertEqual(device.user, self.user)
        self.assertEqual(response.data["data"]["device_name"], "Garden Sensor")
        self.assertTrue(CurrentSensorData.objects.filter(device=device).exists())

    def test_duplicate_device_id_returns_validation_error(self):
        Device.objects.create(
            user=self.user,
            device_id="garden-sensor-02",
            device_name="Existing Sensor",
        )

        response = self.client.post(
            self.url,
            {
                "device_id": "garden-sensor-02",
                "device_name": "Another Sensor",
                "location": "South bed",
                "operation_type": "MONITOR",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("device_id", response.data["errors"])

    def test_device_registration_requires_valid_uppercase_operation_type(self):
        payload = {
            "device_id": "garden-control-01",
            "device_name": "Garden Controller",
            "location": "South bed",
        }
        missing_type_response = self.client.post(self.url, payload, format="json")
        invalid_type_response = self.client.post(
            self.url,
            {**payload, "device_id": "garden-control-02", "operation_type": "Control"},
            format="json",
        )
        control_response = self.client.post(
            self.url,
            {**payload, "operation_type": "CONTROL"},
            format="json",
        )

        self.assertEqual(missing_type_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("operation_type", missing_type_response.data["errors"])
        self.assertEqual(invalid_type_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(control_response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            Device.objects.get(device_id="garden-control-01").operation_type,
            "CONTROL",
        )

    def test_device_creation_requires_authentication(self):
        self.client.force_authenticate(user=None)

        response = self.client.post(
            self.url,
            {
                "device_id": "garden-sensor-03",
                "device_name": "Unauthenticated Sensor",
                "location": "Greenhouse",
                "operation_type": "MONITOR",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class DeviceControlApiTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone="+1234567800",
            full_name="Control User",
            password="test-password",
        )
        self.other_user = CustomUser.objects.create_user(
            phone="+1234567801",
            full_name="Other User",
            password="test-password",
        )
        self.device = Device.objects.create(
            user=self.user,
            device_id="control-device-001",
            device_name="Relay Controller",
            operation_type="CONTROL",
            api_key_hash=make_password("device-test-key"),
        )
        self.component = DeviceComponent.objects.create(
            device=self.device,
            component_name="exhaust_fan",
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_control_request_persists_desired_state_and_is_idempotent_while_pending(self):
        url = reverse("device-control", args=[self.device.device_id])
        payload = {"component_name": "exhaust_fan", "state": "ON"}

        response = self.client.post(url, payload, format="json")
        repeated_response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(repeated_response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(response.data["command_id"], repeated_response.data["command_id"])
        self.assertEqual(DeviceCommand.objects.filter(component=self.component).count(), 1)
        self.component.refresh_from_db()
        self.assertEqual(self.component.desired_state, "ON")
        self.assertIsNone(self.component.reported_state)
        self.assertEqual(self.component.command_status, DeviceCommand.Status.PENDING)

    def test_idempotency_key_returns_same_completed_command(self):
        url = reverse("device-control", args=[self.device.device_id])
        payload = {"component_name": "exhaust_fan", "state": "ON"}
        headers = {"HTTP_IDEMPOTENCY_KEY": "9b9609fc-d2fa-4a81-87d1-ec44da5aa6f9"}

        response = self.client.post(url, payload, format="json", **headers)
        repeated_response = self.client.post(url, payload, format="json", **headers)

        self.assertEqual(response.data["command_id"], repeated_response.data["command_id"])
        self.assertEqual(DeviceCommand.objects.filter(component=self.component).count(), 1)
        command_id = response.data["command_id"]
        device_headers = {"HTTP_X_DEVICE_KEY": "device-test-key"}
        self.client.get(
            reverse("pending-device-command", args=[self.device.device_id]),
            **device_headers,
        )
        self.client.post(
            reverse(
                "acknowledge-device-command",
                args=[self.device.device_id, command_id],
            ),
            {"status": "SUCCESS", "reported_state": "ON"},
            format="json",
            **device_headers,
        )
        replayed_response = self.client.post(url, payload, format="json", **headers)
        self.assertEqual(replayed_response.status_code, status.HTTP_200_OK)
        self.assertEqual(replayed_response.data["command_id"], command_id)

    def test_unconfigured_component_and_monitor_device_are_rejected(self):
        url = reverse("device-control", args=[self.device.device_id])
        response = self.client.post(
            url,
            {"component_name": "unknown_relay", "state": "ON"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(DeviceCommand.objects.count(), 0)

        monitor = Device.objects.create(
            user=self.user,
            device_id="monitor-device-001",
            device_name="Sensor",
        )
        monitor_response = self.client.post(
            reverse("device-control", args=[monitor.device_id]),
            {"component_name": "exhaust_fan", "state": "ON"},
            format="json",
        )
        self.assertEqual(monitor_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_device_owner_is_required_for_control(self):
        self.client.force_authenticate(user=self.other_user)
        response = self.client.post(
            reverse("device-control", args=[self.device.device_id]),
            {"component_name": "exhaust_fan", "state": "ON"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_device_poll_claims_once_and_acknowledgement_updates_reported_state(self):
        command = DeviceCommand.objects.create(component=self.component, state="ON")
        self.component.latest_command = command
        self.component.command_status = DeviceCommand.Status.PENDING
        self.component.save(update_fields=["latest_command", "command_status"])
        poll_url = reverse("pending-device-command", args=[self.device.device_id])
        device_headers = {"HTTP_X_DEVICE_KEY": "device-test-key"}

        poll_response = self.client.get(poll_url, **device_headers)
        repeated_poll = self.client.get(poll_url, **device_headers)

        self.assertEqual(poll_response.status_code, status.HTTP_200_OK)
        self.assertEqual(poll_response.data["command_id"], command.id)
        self.assertEqual(poll_response.data["component_name"], "exhaust_fan")
        self.assertEqual(poll_response.data["state"], "ON")
        self.assertEqual(repeated_poll.status_code, status.HTTP_204_NO_CONTENT)

        ack_url = reverse(
            "acknowledge-device-command",
            args=[self.device.device_id, command.id],
        )
        ack_payload = {"status": "SUCCESS", "reported_state": "ON"}
        ack_response = self.client.post(
            ack_url,
            ack_payload,
            format="json",
            **device_headers,
        )
        repeated_ack = self.client.post(
            ack_url,
            ack_payload,
            format="json",
            **device_headers,
        )

        self.assertEqual(ack_response.status_code, status.HTTP_200_OK)
        self.assertEqual(repeated_ack.status_code, status.HTTP_200_OK)
        command.refresh_from_db()
        self.component.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.SUCCESS)
        self.assertIsNotNone(command.acknowledged_at)
        self.assertEqual(self.component.reported_state, "ON")
        self.assertEqual(self.component.command_status, DeviceCommand.Status.SUCCESS)

    def test_device_key_is_required_and_success_must_report_requested_state(self):
        command = DeviceCommand.objects.create(component=self.component, state="ON")
        self.component.latest_command = command
        self.component.command_status = DeviceCommand.Status.PENDING
        self.component.save(update_fields=["latest_command", "command_status"])
        poll_url = reverse("pending-device-command", args=[self.device.device_id])
        self.assertEqual(self.client.get(poll_url).status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.get(poll_url, HTTP_X_DEVICE_KEY="device-test-key")
        ack_url = reverse(
            "acknowledge-device-command",
            args=[self.device.device_id, command.id],
        )
        response = self.client.post(
            ack_url,
            {"status": "SUCCESS", "reported_state": "OFF"},
            format="json",
            HTTP_X_DEVICE_KEY="device-test-key",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        command.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.PENDING)

    def test_control_detail_includes_component_status(self):
        list_response = self.client.get(reverse("control-device-list"))
        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(list_response.data["data"][0]["device_id"], self.device.device_id)

        response = self.client.get(
            reverse("control-device-detail", args=[self.device.device_id])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data["data"]["device"]["components"][0]["component_name"],
            "exhaust_fan",
        )
        status_response = self.client.get(
            reverse("control-component-status", args=[self.device.device_id])
        )
        self.assertEqual(status_response.data["data"][0]["component_name"], "exhaust_fan")

    def test_unacknowledged_command_times_out_as_failed(self):
        from unittest.mock import patch
        from hydro.api.v1.sensor.views import _expire_stale_commands

        command = DeviceCommand.objects.create(component=self.component, state="ON")
        self.component.latest_command = command
        self.component.command_status = DeviceCommand.Status.PENDING
        self.component.save(update_fields=["latest_command", "command_status"])

        with patch("hydro.api.v1.sensor.views.DEVICE_COMMAND_TIMEOUT_SECONDS", -1):
            _expire_stale_commands(self.device)

        command.refresh_from_db()
        self.component.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.FAILED)
        self.assertIsNone(command.acknowledged_at)
        self.assertEqual(self.component.command_status, DeviceCommand.Status.FAILED)


class SharedDeviceKeyAuthenticationTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone="+1234567810",
            full_name="Monitor Device Owner",
            password="test-password",
        )
        self.monitor = Device.objects.create(
            user=self.user,
            device_id="monitor-auth-001",
            device_name="Authenticated Monitor",
            operation_type="MONITOR",
            api_key_hash=make_password("monitor-device-key"),
        )
        self.client = APIClient()

    def test_monitor_list_only_returns_owned_monitor_devices(self):
        Device.objects.create(
            user=self.user,
            device_id="control-auth-001",
            device_name="Authenticated Control",
            operation_type="CONTROL",
        )
        self.client.force_authenticate(user=self.user)
        response = self.client.get(reverse("monitor-device-list"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([item["device_id"] for item in response.data["data"]], [self.monitor.device_id])

    def test_monitor_telemetry_requires_its_device_key_not_a_user_id(self):
        url = reverse("ingest-telemetry")
        payload = {
            "device_id": self.monitor.device_id,
            "user_id": self.user.pk,
            "operation_type": "MONITOR",
            "temperature": 22.0,
            "humidity": 55.0,
            "tds": 500.0,
            "light_intensity": 800.0,
        }

        rejected = self.client.put(url, payload, format="json")
        accepted = self.client.put(
            url,
            payload,
            format="json",
            HTTP_X_DEVICE_KEY="monitor-device-key",
        )

        self.assertEqual(rejected.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(accepted.status_code, status.HTTP_200_OK)
        self.assertEqual(
            CurrentSensorData.objects.get(device=self.monitor).temperature,
            22.0,
        )

    def test_monitor_key_cannot_poll_control_commands(self):
        response = self.client.get(
            reverse("pending-device-command", args=[self.monitor.device_id]),
            HTTP_X_DEVICE_KEY="monitor-device-key",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
