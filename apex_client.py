"""Neptune Apex REST API client."""

import re
import time
import requests

# Profile rules, as enforced by the Apex web UI (main.js).
PROFILE_TYPES = ("dose", "pump", "radion", "ramp", "sky", "vega", "vortech", "wav", "weather")
PROFILE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,11}")

# Dose profile "mode": pump rate code, plus DOSE_FORWARD when running forward.
DOSE_RATES_ML_MIN = {0: 250, 1: 125, 2: 60, 3: 25, 4: 12, 5: 7}
DOSE_FORWARD = 16


def validate_dose_data(data: dict) -> None:
    """Validate the data of a "dose" profile. Raises ValueError if invalid."""
    expected = {"mode", "count", "time", "amount"}
    if set(data) != expected:
        raise ValueError(
            f"Dose data must have exactly the keys {sorted(expected)}, got {sorted(data)}."
        )

    for key in ("mode", "count", "time"):
        if type(data[key]) is not int:
            raise ValueError(f"Dose '{key}' must be an integer, got {data[key]!r}.")
    if type(data["amount"]) not in (int, float):
        raise ValueError(f"Dose 'amount' must be a number, got {data['amount']!r}.")

    mode, count, seconds, amount = (data[k] for k in ("mode", "count", "time", "amount"))
    rate = DOSE_RATES_ML_MIN.get(mode & ~DOSE_FORWARD)
    if rate is None:
        raise ValueError(
            f"Invalid dose mode {mode}. Must be 0-5 (reverse) or 16-21 (forward)."
        )
    if not 1 <= count <= 255:
        raise ValueError(f"Dose count must be 1-255, got {count}.")
    if not 1 <= seconds <= 65535:
        raise ValueError(f"Dose time must be 1-65535 seconds, got {seconds}.")
    if not 0.1 <= amount <= 1000:
        raise ValueError(f"Dose amount must be 0.1-1000 mL, got {amount}.")
    if round(amount, 1) != amount:
        raise ValueError(f"Dose amount has a 0.1 mL resolution, got {amount}.")
    if seconds * rate * 0.33 / 60 < amount:
        raise ValueError(
            f"Too much dosing in too short of a period: {amount} mL in {seconds} s at "
            f"{rate} mL/min. Increase the dosing rate or the time."
        )
    if amount / rate > 8:
        raise ValueError(
            f"Single dose amount too large: {amount} mL at {rate} mL/min. "
            "Increase the dosing rate or decrease the amount."
        )


class ApexClient:
    """Client for the Neptune Apex local REST API."""

    def __init__(self, host: str, username: str, password: str, timeout: int = 10):
        self.base_url = f"http://{host}"
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()
        self._sid: str | None = None

    def _login(self) -> None:
        """Authenticate and obtain session cookie."""
        r = self.session.post(
            f"{self.base_url}/rest/login",
            json={"login": self.username, "password": self.password, "remember_me": False},
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        r.raise_for_status()
        data = r.json()
        self._sid = data.get("connect.sid")

    def _ensure_auth(self) -> None:
        """Login if we don't have a valid session."""
        if self._sid is None:
            self._login()

    def _get(self, path: str) -> dict:
        """Authenticated GET request with auto-retry on 401."""
        self._ensure_auth()
        url = f"{self.base_url}{path}?_={int(time.time())}"
        r = self.session.get(url, timeout=self.timeout)
        if r.status_code == 401:
            self._login()
            r = self.session.get(url, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _put(self, path: str, data: dict) -> dict:
        """Authenticated PUT request."""
        self._ensure_auth()
        r = self.session.put(
            f"{self.base_url}{path}",
            json=data,
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        if r.status_code == 401:
            self._login()
            r = self.session.put(
                f"{self.base_url}{path}",
                json=data,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, data: dict) -> dict:
        """Authenticated POST request with auto-retry on 401."""
        self._ensure_auth()
        r = self.session.post(
            f"{self.base_url}{path}",
            json=data,
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        if r.status_code == 401:
            self._login()
            r = self.session.post(
                f"{self.base_url}{path}",
                json=data,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
        r.raise_for_status()
        return r.json()

    def _delete(self, path: str) -> dict:
        """Authenticated DELETE request with auto-retry on 401."""
        self._ensure_auth()
        r = self.session.delete(f"{self.base_url}{path}", timeout=self.timeout)
        if r.status_code == 401:
            self._login()
            r = self.session.delete(f"{self.base_url}{path}", timeout=self.timeout)
        r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            # DELETE may return an empty body on success
            return {"status_code": r.status_code}

    # ── Read endpoints ─────────────────────────────────────────────

    def get_status(self) -> dict:
        """Get full system status (inputs + outputs)."""
        return self._get("/rest/status")

    def get_config(self) -> dict:
        """Get full system configuration."""
        return self._get("/rest/config")

    def get_inputs(self) -> list[dict]:
        """Get all probe/sensor readings."""
        status = self.get_status()
        return status.get("inputs", [])

    def get_outputs(self) -> list[dict]:
        """Get all outlet states."""
        status = self.get_status()
        return status.get("outputs", [])

    def get_input_by_name(self, name: str) -> dict | None:
        """Get a specific probe by name (case-insensitive)."""
        for inp in self.get_inputs():
            if inp["name"].lower() == name.lower():
                return inp
        return None

    def get_output_by_name(self, name: str) -> dict | None:
        """Get a specific output by name (case-insensitive)."""
        for out in self.get_outputs():
            if out["name"].lower() == name.lower():
                return out
        return None

    def get_output_config(self, name: str) -> dict | None:
        """Get output configuration (including program) by name."""
        config = self.get_config()
        for oc in config.get("oconf", []):
            if oc["name"].lower() == name.lower():
                return oc
        return None

    def get_profiles(self) -> list[dict]:
        """Get all profiles (ID, name, type, data)."""
        return self._get("/rest/config/pconf")["pconf"]

    def get_profile(self, profile_id: int) -> dict | None:
        """Get a single profile by ID.

        Filters client-side: /rest/config/pconf/{ID} returns the whole list.
        """
        for profile in self.get_profiles():
            if str(profile["ID"]) == str(profile_id):
                return profile
        return None

    def get_profile_references(self, name: str) -> list[dict]:
        """Find program lines that mention a profile name (case-insensitive, whole word)."""
        pattern = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])", re.IGNORECASE)
        return [
            {"output": oc["name"], "line": line.strip()}
            for oc in self.get_config()["oconf"]
            for line in (oc.get("prog") or "").splitlines()
            if pattern.search(line)
        ]

    def get_system_info(self) -> dict:
        """Get system info (hostname, serial, firmware, etc)."""
        status = self.get_status()
        system = status.get("system", {})
        return {
            "hostname": system.get("hostname"),
            "serial": system.get("serial"),
            "software": system.get("software"),
            "hardware": system.get("hardware"),
            "type": system.get("type"),
            "timezone": system.get("timezone"),
        }

    def get_feed_status(self) -> dict:
        """Get current feed cycle status."""
        status = self.get_status()
        feed = status.get("feed", {})
        feed_names = {0: "None", 1: "FeedA", 2: "FeedB", 3: "FeedC", 4: "FeedD"}
        return {
            "active_cycle": feed_names.get(feed.get("name", 0), f"Feed{feed.get('name')}"),
            "active": bool(feed.get("active", 0)),
        }

    def get_power_info(self) -> dict:
        """Get power failure/restore timestamps."""
        status = self.get_status()
        return status.get("power", {})

    # ── Write endpoints ────────────────────────────────────────────

    def create_virtual_output(self, name: str, program: str = "Set OFF") -> dict:
        """Create a new virtual output on the Apex.

        Args:
            name: Virtual output name (e.g. "vo_my_timer")
            program: Initial Apex program (default: "Set OFF")
        """
        payload = {
            "ctype": "Advanced",
            "prog": program,
            "log": False,
            "name": name,
        }
        return self._post("/rest/config/oconf", payload)

    def set_output_state(self, name: str, state: str) -> dict:
        """Set an output to ON, OFF, or AUTO.

        Args:
            name: Output name (e.g. "Heaters", "Skimmer")
            state: "ON", "OFF", or "AUTO"
        """
        state = state.upper()
        if state not in ("ON", "OFF", "AUTO"):
            raise ValueError(f"Invalid state '{state}'. Must be ON, OFF, or AUTO.")

        output = self.get_output_by_name(name)
        if output is None:
            raise ValueError(f"Output '{name}' not found.")

        payload = {
            "did": output["did"],
            "status": [state, "", "OK", ""],
            "type": output["type"],
        }
        return self._put(f"/rest/status/outputs/{output['did']}", payload)

    def set_output_program(self, name: str, program: str) -> dict:
        """Set an output's Apex program.

        Args:
            name: Output name
            program: Full Apex program text (e.g. "Fallback OFF\\nSet ON\\n...")
        """
        oc = self.get_output_config(name)
        if oc is None:
            raise ValueError(f"Output config for '{name}' not found.")

        oc["prog"] = program
        return self._put(f"/rest/config/oconf/{oc['did']}", oc)

    def rename_output(self, name: str, new_name: str) -> dict:
        """Rename an existing output by re-PUTting its config with a new name.

        Preserves the output's did and program. Does NOT rewrite references to the
        old name inside other outlets' programs.

        Args:
            name: Current output name
            new_name: New output name
        """
        oc = self.get_output_config(name)
        if oc is None:
            raise ValueError(f"Output config for '{name}' not found.")

        # Refuse if the new name already belongs to a *different* output.
        existing = self.get_output_config(new_name)
        if existing is not None and existing["did"] != oc["did"]:
            raise ValueError(
                f"An output named '{new_name}' already exists (did={existing['did']})."
            )

        oc["name"] = new_name
        return self._put(f"/rest/config/oconf/{oc['did']}", oc)

    def delete_output(self, name: str) -> dict:
        """Delete an output config from the Apex. DESTRUCTIVE and IRREVERSIBLE.

        Does not check whether other programs still reference the output — the
        caller must verify that before deleting.

        Args:
            name: Output name to delete
        """
        oc = self.get_output_config(name)
        if oc is None:
            raise ValueError(f"Output config for '{name}' not found.")
        return self._delete(f"/rest/config/oconf/{oc['did']}")

    def set_profile(
        self,
        profile_id: int,
        name: str | None = None,
        profile_type: str | None = None,
        data: dict | None = None,
        confirm: str = "",
    ) -> dict:
        """Update a profile, then re-read all profiles to verify the result.

        Raises ValueError if the change is refused; nothing is written then.
        Once the PUT is sent, the outcome is always reported in the returned dict.

        Args:
            profile_id: ID of the profile to change
            name: New name (default: keep)
            profile_type: New type (default: keep). Changing it requires `data`.
            data: Complete new data object (default: keep). Not merged.
            confirm: Must equal the current name if any program references it
        """
        if name is None and profile_type is None and data is None:
            raise ValueError("Nothing to change: provide name, type or data.")

        before = {str(p["ID"]): p for p in self.get_profiles()}
        key = str(profile_id)
        current = before.get(key)
        if current is None:
            raise ValueError(f"Profile ID {profile_id} not found.")

        target = dict(current)
        if name is not None:
            target["name"] = name
        if profile_type is not None:
            target["type"] = profile_type
        if data is not None:
            target["data"] = data

        if not PROFILE_NAME_RE.fullmatch(target["name"]):
            raise ValueError(
                f"Invalid profile name '{target['name']}'. Must be 1-11 characters: "
                "letters, digits, '_' or '-'."
            )
        if target["type"] not in PROFILE_TYPES:
            raise ValueError(
                f"Invalid profile type '{target['type']}'. "
                f"Must be one of: {', '.join(PROFILE_TYPES)}."
            )
        if target["type"] != current["type"] and data is None:
            raise ValueError("Changing the profile type requires the new type's data.")
        if target["type"] == "dose":
            validate_dose_data(target["data"])

        for other_key, other in before.items():
            if other_key != key and other["name"].lower() == target["name"].lower():
                raise ValueError(
                    f"A profile named '{other['name']}' already exists (ID={other['ID']})."
                )

        references = self.get_profile_references(current["name"])
        if references and confirm != current["name"]:
            used = "; ".join(f"{r['output']}: {r['line']}" for r in references)
            raise ValueError(
                f"Profile '{current['name']}' is referenced by output programs ({used}). "
                f"To change it anyway, pass confirm='{current['name']}'."
            )

        result = {"previous": current, "references": references}
        try:
            result["response"] = self._put(f"/rest/config/pconf/{current['ID']}", target)
        except requests.exceptions.JSONDecodeError:
            # Accepted, but the body is not JSON. The re-read below decides.
            result["response"] = None
        except requests.RequestException as e:
            # The Apex may still have applied it (e.g. on timeout), so verify anyway.
            result["write_error"] = str(e)

        return result | self._verify_profile_write(key, target, before)

    def _verify_profile_write(self, key: str, target: dict, before: dict[str, dict]) -> dict:
        """Re-read the profiles and check that only the target changed, as requested."""
        after = {}
        read_error = None
        for attempt in range(3):
            if attempt:
                time.sleep(1)
            try:
                after = {str(p["ID"]): p for p in self.get_profiles()}
                read_error = None
            except (requests.RequestException, KeyError) as e:
                read_error = str(e)
                continue
            if after.get(key) == target:
                break

        if read_error is not None:
            return {"verified": False, "problem": f"Could not re-read profiles: {read_error}"}

        side_effects = [
            {"ID": k, "before": before.get(k), "after": after.get(k)}
            for k in sorted(before.keys() | after.keys(), key=int)
            if k != key and before.get(k) != after.get(k)
        ]
        result = {"profile": after.get(key)}
        problems = []
        if after.get(key) != target:
            problems.append("the target profile does not match what was requested")
        if side_effects:
            problems.append("other profiles changed")
            result["side_effects"] = side_effects
        if problems:
            result["problem"] = "After writing, " + " and ".join(problems) + "."
        return {"verified": not problems, **result}

    def get_layout(self) -> dict:
        """Get the dashboard layout (tile sections) from the local Apex."""
        return self._get("/rest/layout")

    def set_layout(self, sections: list[str]) -> dict:
        """Overwrite the local Apex dashboard layout.

        The layout resource only accepts POST (PUT/PATCH return 501 Not
        Implemented on this firmware).

        Args:
            sections: list of section strings, each a comma-separated list of tile
                ids (output/input dids, control ids, and widget tokens).
        """
        return self._post("/rest/layout", {"sections": sections})

    def trigger_feed(self, cycle: str = "A") -> dict:
        """Trigger a feed cycle (A, B, C, or D)."""
        cycle = cycle.upper()
        if cycle not in ("A", "B", "C", "D"):
            raise ValueError(f"Invalid feed cycle '{cycle}'. Must be A, B, C, or D.")

        cycle_num = {"A": 1, "B": 2, "C": 3, "D": 4}[cycle]
        self._ensure_auth()
        r = self.session.post(
            f"{self.base_url}/rest/status/feed/{cycle_num}",
            json={"active": 1, "name": cycle_num},
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        if r.status_code == 401:
            self._login()
            r = self.session.post(
                f"{self.base_url}/rest/status/feed/{cycle_num}",
                json={"active": 1, "name": cycle_num},
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
        r.raise_for_status()
        return {"feed_cycle": f"Feed{cycle}", "triggered": True}

    def cancel_feed(self) -> dict:
        """Cancel the currently active feed cycle."""
        self._ensure_auth()
        r = self.session.post(
            f"{self.base_url}/rest/status/feed/0",
            json={"active": 0, "name": 0},
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        if r.status_code == 401:
            self._login()
            r = self.session.post(
                f"{self.base_url}/rest/status/feed/0",
                json={"active": 0, "name": 0},
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
        r.raise_for_status()
        return {"feed_cycle": "None", "cancelled": True}
