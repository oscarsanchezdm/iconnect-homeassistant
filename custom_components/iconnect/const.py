"""Constants for Domusa iConnect."""

DOMAIN = "iconnect"
DEFAULT_SCAN_INTERVAL = 300  # 5 minutes (cloud)
DEFAULT_LOCAL_SCAN_INTERVAL = 30  # fallback poll when using MQTT push

API_BASE = "https://ic-api-app.azurewebsites.net/api"
APP_ID = "com.domusateknik.iconnect"

CONF_BOILER_ID = "boiler_id"
CONF_BOILER_MODEL = "boiler_model"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_SCHEDULE_ACS_ID = "schedule_acs_id"
CONF_SCHEDULE_HEAT_ID = "schedule_heat_id"
CONF_CONNECTION = "connection"
CONF_MQTT_PREFIX = "mqtt_prefix"

CONNECTION_CLOUD = "cloud"
CONNECTION_LOCAL_MQTT = "local_mqtt"
DEFAULT_MQTT_PREFIX = "domusa"

FLOW_SETPOINT_MIN = 40.0
FLOW_SETPOINT_MAX = 75.0
FLOW_SETPOINT_STEP = 5.0

# Pellet / classic boiler operating modes (modofunccaldera)
MODE_OFF = 0
MODE_HEATING_ONLY = 1
MODE_WINTER = 2
MODE_SUMMER = 3

MODOFUNCCALDERA_OPTIONS = {
    # Do not use option id "off" — HA Select treats state "off" as entity off.
    MODE_OFF: "boiler_off",
    MODE_HEATING_ONLY: "heating_only",
    MODE_WINTER: "winter",
    MODE_SUMMER: "summer",
}

ZONE_CD = "cd"
ZONE_CM1 = "cm1"
ZONE_CM2 = "cm2"
ZONE_ACS = "acs"
