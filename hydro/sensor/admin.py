from django.contrib import admin

from sensor.models import (
    CurrentSensorData,
    DailySensorSummary,
    Device,
    DeviceCommand,
    DeviceComponent,
    PlantCategory,
    SensorDataHistory,
    WarningAlarm,
)


class DeviceComponentInline(admin.TabularInline):
    model = DeviceComponent
    extra = 0
    readonly_fields = (
        "desired_state",
        "reported_state",
        "command_status",
        "command_created_at",
        "acknowledged_at",
        "latest_command",
    )


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("device_name", "device_id", "user", "operation_type", "is_active")
    list_filter = ("operation_type", "is_active")
    search_fields = ("device_name", "device_id", "user__phone")
    inlines = [DeviceComponentInline]


admin.site.register(DeviceCommand)
admin.site.register(CurrentSensorData)
admin.site.register(SensorDataHistory)
admin.site.register(DailySensorSummary)
admin.site.register(WarningAlarm)
admin.site.register(PlantCategory)