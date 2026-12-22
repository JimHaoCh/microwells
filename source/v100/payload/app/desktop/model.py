"""Pure desktop project model. No ports are opened and no commands are issued.

Protocol files use v2 when an individual bore is set. As in the v0.2.1
editor, the planner and the independent hardware validator always receive v1.
"""
from copy import deepcopy
from datetime import datetime
import json
import math
import re
import unicodedata
from uuid import uuid4

from executor import (_validate_chip_rinse, _validate_inventory, _validate_prime, _validate_tubing as validate_tubing,
                      _prime_strokes, number)
from hardware import PUMP_MODEL, VALVE_MODEL
from endpoint066 import tolerance


MAX_BYTES = 2 * 1024 * 1024
BAUDRATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
CONTINUOUS_RATES = (60, 120)
ROLES = ("unused", "reagent", "wash", "chip", "waste")


def rates_for(project):
    """Only released continuous rates. No file, preset or planning note can raise this ceiling."""
    return CONTINUOUS_RATES


def unsupported_rate_steps(project):
    """Return 1-based step numbers without mutating imported legacy recipes.

    Structural validation is separate. A prime uses one setting in both
    directions, whereas an infusion or wash has two independent rates.
    """
    steps = project.get("steps") if isinstance(project, dict) else None
    if not isinstance(steps, list):
        return ()
    bad = []
    available = rates_for(project)
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict) or step.get("type") not in ("infuse", "wash", "chip_rinse", "prime"):
            continue
        keys = ("flowUlMin",) if step["type"] == "prime" else ("flowUlMin", "aspirateFlowUlMin")
        rates = CONTINUOUS_RATES if step["type"] == "prime" else available
        if any(step.get(k) not in rates for k in keys):
            bad.append(i)
    return tuple(bad)


def default_project(lang="zh"):
    """New recipes default to continuous chip delivery. Saved recipes are never upgraded here."""
    zh = lang == "zh"
    names = (["Microwell 晶片"] + [f"試劑 {i}" for i in range(1, 6)] + ["清洗液", "廢液"]
             if zh else ["Microwell chip"] + [f"Reagent {i}" for i in range(1, 6)] + ["Wash buffer", "Waste"])
    roles = ["chip"] + ["reagent"] * 5 + ["wash", "waste"]
    serial = dict(port="", address=128, baudrate=9600)

    def infusion(source):
        return dict(id=str(uuid4()), type="infuse", sourcePort=source, chipPort=1, volumeUl=100,
                    transitionUl=20, flowUlMin=60, aspirateFlowUlMin=120,
                    conditioningUl=0, conditioningCycles=0, wastePort=8)

    return dict(format="microwell-workflow", version=1, name="Microwell 範例" if zh else "Microwell assay",
                experiment=dict(id="MW-" + uuid4().hex[:10], chipId="", operator="", notes=""),
                hardware=dict(pumpModel=PUMP_MODEL, valveModel=VALVE_MODEL, capacityUl=250,
                              usableCapacityUl=250, pump=serial.copy(), valve=serial.copy()),
                ports=[dict(id=i+1, role=role, name=names[i]) for i, role in enumerate(roles)],
                steps=[infusion(2), dict(id=str(uuid4()), type="wash", washPort=7, wastePort=8,
                                         volumeUl=100, cycles=1, flowUlMin=120, aspirateFlowUlMin=120),
                       infusion(3)])


def _finite(n):
    try:
        return type(n) in (float, int) and math.isfinite(n)
    except OverflowError:
        return False


def default_tubing():
    return dict(innerDiameterMm=0.8, commonCm=None, portsCm={})


def diameter(tubing, port_id=None):
    t = tubing or {}
    bore = (t.get("commonDiameterMm") if port_id is None else
            (t.get("portsDiameterMm") or {}).get(str(port_id)))
    return t.get("innerDiameterMm") if bore is None else bore


def per_cm(diameter):
    if not _finite(diameter) or diameter <= 0:
        return None
    r = diameter / 2
    value = math.pi * (r * r) * 10
    return value if 0 < value < math.inf else None


def segment_volume(rate, length):
    if rate is None or not _finite(length) or length < 0:
        return None
    value = rate * length
    return value if length == 0 or 0 < value < math.inf else None


def tubing_volumes(tubing, source_id, outlet_id):
    t = tubing or {}

    def branch(port):
        if str(port) not in {str(i) for i in range(1, 9)}:
            return None
        return segment_volume(per_cm(diameter(t, port)), t.get("portsCm", {}).get(str(port)))

    def add(a, b):
        return a + b if a is not None and b is not None and math.isfinite(a + b) else None

    source, outlet = branch(source_id), branch(outlet_id)
    common = segment_volume(per_cm(diameter(t)), t.get("commonCm"))
    intake = add(source, common)
    return dict(perCm=per_cm(t.get("innerDiameterMm")), source=source, common=common, outlet=outlet,
                intake=intake, delivery=add(common, outlet), total=add(intake, outlet))


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _text(s, limit, empty=False):
    return (isinstance(s, str) and (empty or bool(s.strip())) and len(s.encode("utf-16-le")) <= 2 * limit
            and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", s))


def _check_tree(project):
    """Keep untrusted input bounded, including extra fields preserved for round trips."""
    count = 0

    def visit(v, depth):
        nonlocal count
        count += 1
        _require(count <= 100000 and depth <= 32, "Protocol is too large or deeply nested.")
        if isinstance(v, dict):
            for k, child in v.items():
                _require(isinstance(k, str) and k not in ("__proto__", "prototype", "constructor"),
                         "Invalid protocol field name.")
                k.encode("utf-8")
                visit(child, depth + 1)
        elif isinstance(v, list):
            for child in v:
                visit(child, depth + 1)
        elif isinstance(v, str):
            v.encode("utf-8")
        elif v is not None and not isinstance(v, bool):
            _require(_finite(v), "Invalid JSON value or non-finite number.")

    visit(project, 0)


def _calibration(data):
    bad = "Invalid calibration record."
    _require(isinstance(data, dict) and data.keys() == {"dead", "flow"}, bad)
    seen = set()
    for kind, records in data.items():
        _require(isinstance(records, list) and len(records) <= 100, bad)
        fields = {"id": 128, "stepId": 128, "key": 4096, "at": 24, "experimentId": 64,
                  "chipId": 64, "notes": 240}
        extra = {"firstUl", "stableUl"} if kind == "dead" else {"seconds", "volumeUl", "massMg", "density"}
        for r in records:
            _require(isinstance(r, dict) and r.keys() == fields.keys() | extra |
                     {"sourcePort", "chipPort", "flowUlMin"}, bad)
            for k, size in fields.items():
                _require(_text(r[k], size, k in ("chipId", "notes")), bad)
            _require(r["id"] not in seen, bad)
            seen.add(r["id"])
            parsed = datetime.fromisoformat(r["at"])
            _require(parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z") == r["at"]
                     and r["at"].endswith("Z"), bad)
            for k in ("sourcePort", "chipPort"):
                number(r[k], k, 1, 8, True)
            _require(r["sourcePort"] != r["chipPort"], bad)
            target = number(r["flowUlMin"], "Rate", 1)
            if kind == "dead":
                _require(number(r["stableUl"], "Stable volume") >= number(r["firstUl"], "First volume")
                         and r["stableUl"] > 0, bad)
            else:
                _require(number(r["seconds"], "Time") > 0 and number(r["volumeUl"], "Volume") > 0, bad)
                measured = r["volumeUl"] / r["seconds"] * 60
                _require(measured > 0 and math.isfinite((measured / target - 1) * 100), bad)
                if r["massMg"] is not None or r["density"] is not None:
                    _require(number(r["massMg"], "Mass") > 0 and number(r["density"], "Density") > 0
                             and r["massMg"] / r["density"] == r["volumeUl"], bad)


def _check_header(p):
    _check_tree(p)
    _require(isinstance(p, dict) and p.get("format") == "microwell-workflow"
             and type(p.get("version")) is int and p["version"] == 1, "Unsupported Microwell protocol format.")
    _require(_text(p.get("name"), 120), "Enter a protocol name (1–120 characters).")
    if "experiment" in p:
        ex = p["experiment"]
        limits = {"id": 64, "chipId": 64, "operator": 64, "notes": 500}
        _require(isinstance(ex, dict) and ex.keys() == limits.keys() and
                 all(_text(ex[k], size, k != "id") for k, size in limits.items()), "Invalid experiment details.")
    if "calibration" in p:
        _calibration(p["calibration"])
    h = p.get("hardware")
    _require(isinstance(h, dict) and h.get("capacityUl") == 250, "Expected a 250 µL pump configuration.")
    _require(number(h.get("usableCapacityUl"), "Usable capacity", 0, 250) > 0, "Enter usable capacity in µL.")
    tolerance(h)
    for key in ("pump", "valve"):
        d = h.get(key)
        _require(isinstance(d, dict) and _text(d.get("port"), 256, True)
                 and _text(h.get(key+"Model"), 120), f"Invalid {key} configuration.")
        _require(number(d.get("address"), key + " address", 1, 247, True) != 127,
                 "Address 127 is reserved.")
        _require(d.get("baudrate") in BAUDRATES, f"Unsupported {key} baud rate.")
    if "usbPairing" in h:
        # A malformed binding must never become an unpaired/manual connection.
        # Current physical identity is separately verified by the hardware layer.
        paired = h["usbPairing"]
        bad = "USB pairing does not match the two device configurations."
        _require(isinstance(paired, dict) and paired.keys() == {"pump", "valve"}, bad)
        _require(h["pump"]["port"].strip().casefold() != h["valve"]["port"].strip().casefold(), bad)
        for key in ("pump", "valve"):
            binding = paired[key]
            _require(isinstance(binding, dict) and h[key]["port"].strip()
                     and all(binding.get(field) == h[key][field] for field in ("port", "baudrate", "address")), bad)
            for field in ("serial_number", "location", "hardware_id"):
                _require(binding.get(field) is None or isinstance(binding[field], str), bad)
            for field in ("vid", "pid"):
                _require(binding.get(field) is None or type(binding[field]) is int, bad)
    if "tubing" in h:
        validate_tubing(h["tubing"])
    ports, names = {}, set()
    _require(isinstance(p.get("ports"), list) and len(p["ports"]) == 8, "Specify all 8 ports.")
    for port in p["ports"]:
        _require(isinstance(port, dict) and port.get("role") in ROLES, "Invalid port role.")
        pid = number(port.get("id"), "Port", 1, 8, True)
        _require(pid not in ports and _text(port.get("name"), 64, port["role"] == "unused"),
                 f"Invalid name or duplicate port P{pid}.")
        ports[pid] = port
        if port["role"] != "unused":
            key = unicodedata.normalize("NFKC", port["name"].strip()).casefold()
            _require(key not in names, f"Duplicate active port name at P{pid}.")
            names.add(key)
    if "inventory" in p:
        # Keep an undersupplied draft editable. The hardware checker blocks execution.
        _validate_inventory(p["inventory"], ports, dict.fromkeys(ports, 0))
    return ports


def _duration(volume, rate):
    _require(number(rate, "Rate") > 0, "Rate must be positive (µL/min).")
    seconds = volume * 60.0 / rate
    _require(0 < seconds < math.inf, "Duration is outside the supported numeric range.")
    return seconds


def _validate_step(s, ports, capacity, prime):
    kind = s.get("type")

    def role(key, wanted):
        pid = number(s.get(key), key, 1, 8, True)
        _require(ports[pid]["role"] == wanted, f"P{pid} must have the {wanted} role.")

    if prime:
        _validate_prime(s, ports, capacity)
        return 4 * len(_prime_strokes(s))
    if kind in ("wait", "checkpoint"):
        _require(_text(s.get("label"), 120), "Enter an instruction (1–120 characters).")
        if kind == "wait":
            number(s.get("durationSec"), "Wait duration (s)", 0, 604800)
        else:
            _require(set(s) == {"id", "type", "label"}, "Unexpected checkpoint fields.")
        return 1
    if kind == "chip_rinse":
        _, cycles = _validate_chip_rinse(s, ports, capacity)
        return cycles * 4
    _require(kind in ("infuse", "wash"), "Invalid step. Run priming separately.")
    volume = number(s.get("volumeUl"), "Volume (µL)")
    _require(volume > 0, "Enter a positive volume (µL).")
    if kind == "wash":
        role("washPort", "wash")
        role("wastePort", "waste")
        count = number(s.get("cycles"), "Wash cycles", 1, 100, True)
    else:
        role("sourcePort", "reagent")
        role("chipPort", "chip")
        volume += number(s.get("transitionUl"), "Displacement (µL)")
        number(s.get("flowUlMin"), "Average rate (µL/min)", 1)
        number(s.get("pulseVolumeUl", 1), "Pulse (µL)", 1, 250, True)
        prep = number(s.get("conditioningUl"), "Conditioning volume (µL)", 0, capacity)
        cycles = number(s.get("conditioningCycles"), "Conditioning cycles", 0, 100, True)
        _require(bool(prep) == bool(cycles), "Conditioning volume and count must both be zero or both positive.")
        if cycles:
            role("wastePort", "waste")
            _duration(prep, s.get("aspirateFlowUlMin"))
        count = 1 + cycles
    _require(volume <= capacity + 1e-9, f"Required volume exceeds usable capacity ({capacity} µL).")
    _duration(volume, s.get("aspirateFlowUlMin"))
    _duration(volume, s.get("flowUlMin"))
    return count * 4


def validate(project, *, allow_empty=False, prime=False):
    ports = _check_header(project)
    steps = project.get("steps")
    _require(isinstance(steps, list) and (allow_empty or steps) and len(steps) <= 500,
             "Include between 1 and 500 steps.")
    if prime:
        _require(len(steps) == 1 and isinstance(steps[0], dict) and steps[0].get("type") == "prime",
                 "Run priming separately.")
    ids, count = set(), 0
    for i, step in enumerate(steps, 1):
        _require(isinstance(step, dict) and _text(step.get("id"), 128) and step["id"] not in ids,
                 f"Step {i} has an invalid or duplicate ID.")
        ids.add(step["id"])
        try:
            count += _validate_step(step, ports, project["hardware"]["usableCapacityUl"], prime)
        except ValueError as exc:
            raise ValueError(f"Step {i} · {exc}") from exc
    _require(count <= 10000, "The protocol expands to more than 10,000 actions.")


def _has_bores(p):
    h = p.get("hardware")
    t = h.get("tubing") if isinstance(h, dict) else None
    if not isinstance(t, dict):
        return False
    bores = t.get("portsDiameterMm")
    return t.get("commonDiameterMm") is not None or (isinstance(bores, dict) and
                                                       any(v is not None for v in bores.values()))


def serialize(project, *, allow_empty=False):
    validate(project, allow_empty=allow_empty)
    target = dict(project, version=2) if _has_bores(project) else project
    raw = json.dumps(target, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    _require(len(raw.encode("utf-8")) <= MAX_BYTES, "Protocol exceeds 2 MiB.")
    return raw


def _unique(items):
    data = dict(items)
    _require(len(data) == len(items), "Duplicate JSON field.")
    return data


def parse(text, *, allow_empty=False):
    _require(isinstance(text, str) and len(text.encode("utf-8")) <= MAX_BYTES, "Expected JSON up to 2 MiB.")
    try:
        project = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_unique)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid protocol JSON.") from exc
    if isinstance(project, dict) and project.get("version") == 2 and _has_bores(project):
        project["version"] = 1
    validate(project, allow_empty=allow_empty)
    return project


def _warnings(p, prime):
    warnings = []

    def warn(code, message, **context):
        warnings.append(dict(code=code, message=message, **context))

    pump, valve = p["hardware"]["pump"], p["hardware"]["valve"]
    if pump["port"].strip() and pump["port"].strip().casefold() == valve["port"].strip().casefold():
        if pump["address"] == valve["address"]:
            warn("SHARED_ADDRESS", "Shared bus addresses must differ.")
        if pump["baudrate"] != valve["baudrate"]:
            warn("SHARED_BAUDRATE", "Shared bus baud rates must match.")
    last, washed = None, False
    for s in p["steps"]:
        kind, sid = s["type"], s["id"]
        if kind == "chip_rinse":
            last, washed = s["washPort"], True
            warn("RINSE_CHIP", "Verify the P1 chip outlet to external waste and actual displacement.", stepId=sid)
            continue
        if kind not in ("infuse", "wash"):
            continue
        for key in (("volumeUl", "transitionUl", "conditioningUl") if kind == "infuse" else ("volumeUl",)):
            if not float(s[key]).is_integer():
                warn("HARDWARE_VOLUME_RESOLUTION", "Hardware requires whole µL.", field=key, stepId=sid)
        for key in ("aspirateFlowUlMin", "flowUlMin"):
            if s[key] not in rates_for(p):
                warn("HARDWARE_FLOW_RESOLUTION", "Select a supported rate of 60 or 120 µL/min.", field=key, stepId=sid)
        if kind == "wash":
            washed = True
        else:
            if not s["conditioningCycles"] and (washed or last not in (None, s["sourcePort"])):
                warn("CONDITIONING_SKIPPED", "Verify carryover when changing sources.", stepId=sid)
            washed, last = False, s["sourcePort"]
    warn("HARDWARE_UNVERIFIED", "Verify delivery and timing on the physical devices.")
    warn("TIME_ESTIMATE", "Estimated time excludes switching, motion confirmation and communication.")
    warn("INITIAL_STATE", "The timing estimate assumes an empty pump.")
    if prime:
        warn("PRIME_TRAVEL", "Piston travel only. Check the chip inlet separately.")
    if any(s["type"] == "checkpoint" for s in p["steps"]):
        warn("CHECKPOINT_TIME", "Manual confirmation time is excluded.")
    if last is not None:
        warn("TRANSITION_UNCALIBRATED", "Check actual line displacement before use.")
    return warnings


def plan(project):
    """Create an independent timeline estimate. No action list goes to the driver."""
    steps = project.get("steps") if isinstance(project, dict) else None
    prime = (isinstance(steps, list) and len(steps) == 1 and isinstance(steps[0], dict)
             and steps[0].get("type") == "prime")
    validate(project, prime=prime)
    p = deepcopy(project)
    rates = CONTINUOUS_RATES if prime else rates_for(p)
    actions, strokes = [], []
    consumption = dict.fromkeys(range(1, 9), 0)
    ports = {r["id"]: "P" + str(r["id"]) + " · " + r["name"] for r in p["ports"]}
    dose = displacement = waste = chip_rinse = 0

    def add(s, kind, port, phase, duration, known, label, **extra):
        actions.append(dict(id=f"{s['id']}/action-{len(actions)+1}", stepId=s["id"], type=kind,
                            portId=port, phase=phase, durationSec=duration, durationKnown=known,
                            label=label, **extra))

    def transfer(s, src, dst, amount, draw, push, phase):
        chip = phase == "delivery"
        start = "preparation" if chip else phase
        consumption[src] += amount
        add(s, "select", src, start, 0, False, "Select " + ports[src])
        add(s, "aspirate", src, start, amount * 60 / draw, True,
            f"Aspirate from {ports[src]}: {amount} µL", volumeUl=amount, flowUlMin=draw,
            deliveryMode="continuous" if draw in rates else "unsupported", pistonFromUl=0, pistonToUl=amount)
        add(s, "select", dst, phase, 0, False, "Select " + ports[dst])
        extra = dict(deliveryMode="continuous" if push in rates else "unsupported")
        label = f"Dispense to {ports[dst]}: {amount} µL"
        if chip:
            extra.update(formalVolumeUl=s["volumeUl"], transitionUl=s["transitionUl"], sourcePort=src)
            rate = f"continuous delivery {push} µL/min"
            if push not in rates:
                rate = f"saved rate {push} µL/min (disabled)"
            label = (f"{ports[src]} → {ports[dst]}; displacement {s['transitionUl']} + "
                     f"target {s['volumeUl']} µL; {rate}")
        add(s, "dispense", dst, phase, amount * 60 / push, True, label, volumeUl=amount, flowUlMin=push,
            pistonFromUl=amount, pistonToUl=0, **extra)

    for s in p["steps"]:
        kind = s["type"]
        if kind == "prime":
            strokes = list(_prime_strokes(s))
            for idx, amount in enumerate(strokes, 1):
                transfer(s, s["sourcePort"], 8, amount, s["flowUlMin"], s["flowUlMin"], kind)
                for action in actions[-4:]:
                    action.update(primeIndex=idx, primeCount=len(strokes), primeStrokeUl=amount)
                waste += amount
        elif kind == "chip_rinse":
            for _ in range(int(s["cycles"])):
                transfer(s, s["washPort"], s["chipPort"], s["volumeUl"],
                         s["aspirateFlowUlMin"], s["flowUlMin"], kind)
                chip_rinse += s["volumeUl"]
        elif kind == "wash":
            for _ in range(int(s["cycles"])):
                transfer(s, s["washPort"], s["wastePort"], s["volumeUl"],
                         s["aspirateFlowUlMin"], s["flowUlMin"], kind)
                waste += s["volumeUl"]
        elif kind == "infuse":
            draw = s["aspirateFlowUlMin"]
            for _ in range(int(s["conditioningCycles"])):
                transfer(s, s["sourcePort"], s["wastePort"], s["conditioningUl"], draw, draw, "conditioning")
                waste += s["conditioningUl"]
            transfer(s, s["sourcePort"], s["chipPort"], s["volumeUl"] + s["transitionUl"],
                     draw, s["flowUlMin"], "delivery")
            dose += s["volumeUl"]
            displacement += s["transitionUl"]
        else:
            add(s, kind, None, kind, s.get("durationSec", 0), kind == "wait", s["label"])
    total = sum(a["durationSec"] for a in actions)
    _require(math.isfinite(total), "Estimated time is outside the supported range.")
    result = dict(actions=actions, projectSnapshot=p, totalSeconds=total, totalDoseUl=dose,
                  totalTransitionUl=displacement, totalWasteUl=waste, totalChipRinseUl=chip_rinse, perPortConsumption=consumption,
                  excludesValveTime=True, warnings=_warnings(p, prime))
    if prime:
        result.update(strokes=strokes, volumeBasis="nominal-piston")
    return result
