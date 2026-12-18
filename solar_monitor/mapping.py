"""Translate DessMonitor column titles into one schema for every inverter.

Keys are the titles returned by the API, including its own spelling mistakes.
Names carry their unit. Battery Wh counters are left out on purpose: the API
derives them as Ah times the present voltage, so they go down as well as up.
"""

from __future__ import annotations

# SRNE ASF4880U200-H (SolarNicko). battery_current_a is negative when charging.
SRNE_SPLIT_PHASE = {
    "The current state of the machine": "operating_mode",
    "Battery voltage": "battery_voltage_v",
    "Battery current": "battery_current_a",
    "Battery SOC": "battery_soc_percent",
    "charging power": "battery_charging_power_w",
    "L1:Mains voltage": "grid_voltage_v",
    "L2:Mains voltage": "grid_l2_voltage_v",
    "Grid frequency": "grid_frequency_hz",
    "Solar panel 1 voltage": "pv1_voltage_v",
    "Solar panel 2 voltage": "pv2_voltage_v",
    "Solar panel 1 current": "pv1_current_a",
    "Solar panel 2 current": "pv2_current_a",
    "Solar panel 1 power": "pv1_power_w",
    "Solar panel 2 power": "pv2_power_w",
    "Solar total panel power": "pv_power_w",
    "Inverter A phase voltage": "output_voltage_v",
    "L2:Output voltage": "output_l2_voltage_v",
    "Total active power of the load": "load_power_w",
    "Load A phase active power": "load_l1_power_w",
    "L2:Load active power": "load_l2_power_w",
    "A phase load rate": "load_percent",
    "L2:Load rate": "load_l2_percent",
    "PV radiator temperature": "pv_temperature_c",
    "Inverter radiator temperature": "inverter_temperature_c",
    "Temperature of transformer": "transformer_temperature_c",
    "PV power generation on the day": "pv_energy_today_kwh",
    "The electricity consumption of the load on the day": "load_energy_today_kwh",
    "The load consumes electricity from the mains on the same day": (
        "load_grid_energy_today_kwh"
    ),
    "Battery charging ampere hours in the same day": "battery_charge_today_ah",
    "Battery discharge ampere hours per day": "battery_discharge_today_ah",
    "PV cumulative power generation": "pv_energy_total_kwh",
    "Load cumulative power consumption": "load_energy_total_kwh",
    "The load accumulates the power consumption of the mains power": (
        "load_grid_energy_total_kwh"
    ),
    "The battery accumulates ampere-hours of charge": "battery_charge_total_ah",
    "The cumulative number of ampere hours of battery discharge": (
        "battery_discharge_total_ah"
    ),
    "Battery type": "battery_type",
    "Output mode": "output_priority",
    "Charging mode": "charger_priority",
}

# Solar Home.
SINGLE_PHASE = {
    "Operating mode": "operating_mode",
    "Grid Voltage": "grid_voltage_v",
    "Grid Frequency": "grid_frequency_hz",
    "Grid Power": "grid_power_w",
    "AC charging power": "ac_charging_power_w",
    "Output Voltage": "output_voltage_v",
    "Output Active Power": "load_power_w",
    "Output Apparent Power": "load_apparent_power_va",
    "Load Percent": "load_percent",
    "Battery Voltage": "battery_voltage_v",
    "Battery Current": "battery_current_a",
    "PV Voltage": "pv1_voltage_v",
    "PV Current": "pv1_current_a",
    "PV Power": "pv_power_w",
    "PV Charge Power": "pv_charge_power_w",
    "DC Module Termperature": "pv_temperature_c",
    "INV Module Termperature": "inverter_temperature_c",
    "Output priority": "output_priority",
    "Charger Source Priority": "charger_priority",
}

BY_DEVCODE = {2548: SRNE_SPLIT_PHASE, 2376: SINGLE_PHASE}

# Models whose day data has no charge level. The live view shows one; without a
# link to the battery's BMS the inverter estimates it from the battery voltage.
LEVEL_FROM_LIVE_VIEW = frozenset({2376})

# Battery limits read from the portal's settings, by setting id. The first is
# where the house moves to the grid in SBU mode, the second where the inverter
# stops using the battery when there is no grid.
SETTINGS_FROM_PORTAL = {
    2376: {
        "bat_eybond_ctrl_71": "setting_battery_to_grid_v",
        "bat_eybond_ctrl_73": "setting_battery_cutoff_v",
    }
}

# Stored battery_current_a is negative while charging on every model. These models
# report the opposite sign, so their values are inverted when parsed.
INVERTED = {2376: frozenset({"battery_current_a"})}

TEXT_FIELDS = frozenset(
    {"operating_mode", "battery_type", "output_priority", "charger_priority"}
)

# "contravariant" is the API's mistranslation of "inverting".
OPERATING_MODES = {"contravariant": "inverter", "mains mode": "mains"}
