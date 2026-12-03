# Control device HTTP contract

`operation_type` is required at device registration and accepts `MONITOR` or
`CONTROL`. Both device types use the same per-device API key mechanism. Generate
a key after registering either device type:

```powershell
python manage.py provision_device_key <device_id>
```

The command prints the key once. Provision it directly into that ESP32's secure
configuration; Django stores only its password hash. Do not send the key to or
store it in the frontend. Use HTTPS/TLS for device requests outside a trusted,
isolated network.

## Frontend APIs

All frontend calls use the existing user JWT authentication:

- `GET /api/v1/sensor/monitordevices/list/` returns the authenticated user's
  active Monitor devices.
- `GET /api/v1/sensor/controldevices/list/` returns owned control devices and
  their configured components.
- `GET /api/v1/sensor/controldevices/<device_id>/` returns one owned control
  device and its components.
- `POST /api/v1/sensor/controldevices/<device_id>/control/` accepts
  `{"component_name":"exhaust_fan","state":"ON"}`. It returns a command ID and
  `PENDING`; this is not confirmation that the relay changed. Frontend requests
  include an `Idempotency-Key` UUID so retries return the same command.

Configure component names under the device's Components section in Django
admin. Names are unique per device and should match the ESP32's GPIO mapping.
The component status API response reports the requested state separately from
the last state confirmed by the ESP32.

## ESP32 APIs

Send the provisioned key in `X-Device-Key` for device requests. Monitor
telemetry uses:

- `PUT /api/v1/sensor/sensorreading/` with `device_id` and sensor fields. Django
  derives device ownership from the registered device and key; the caller must
  not provide a trusted user ID.

Control devices use the same key validation for these endpoints:

- `GET /api/v1/sensor/iot/<device_id>/commands/pending/` returns one command
  with `command_id`, `component_name`, and `state`, or HTTP 204 when there is
  no command. A command is claimed once; a repeated poll does not reissue it.
- `POST /api/v1/sensor/iot/<device_id>/commands/<command_id>/ack/` accepts
  `{"status":"SUCCESS","reported_state":"ON"}` after GPIO execution, or
  `{"status":"FAILED","error_message":"..."}` if execution fails.

Successful acknowledgements must report the requested state. Repeating an
identical acknowledgement is safe. Unacknowledged commands are marked FAILED
after five minutes and become visible as failed in the frontend. The ESP32
firmware must map each configured component name to the correct board GPIO and
relay polarity; this repository does not contain ESP32 firmware or a board pin
map.

Operation type limits device permissions: Monitor keys can submit telemetry but
cannot poll commands; Control keys can poll and acknowledge commands.
