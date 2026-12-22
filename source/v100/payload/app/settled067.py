"""V0.6.7. An observed endpoint is not a command and never confirms delivery."""

def within_limits(project, step, phase, port, target, actual, tolerance, changes):
    """Guard the useful dose, full stroke and known inventory for the entire job.

    The source/waste budgets already cover nominal strokes. Include every prior
    accepted delta exactly once, without silently editing a saved recipe.
    """
    if (type(actual) is not int or type(tolerance) is not int or tolerance not in (2,3)
            or not 0 < abs(actual-target) <= tolerance
            or not 0 < actual <= min(250, project["hardware"]["usableCapacityUl"])):
        return None
    if phase == "preparation" and step["type"] == "infuse":
        if actual <= step["transitionUl"]:
            return None
        source, dest = step["sourcePort"], None
    elif phase == "conditioning" and step["type"] == "infuse":
        source, dest = step["sourcePort"], step["wastePort"]
    elif phase == step["type"] and phase in ("wash","chip_rinse"):
        source = step["washPort"]
        dest = step["wastePort"] if phase == "wash" else None
    else:
        return None
    if source != port:
        return None
    result = changes.copy()
    for pid in (source, dest):
        if pid is not None:
            result[pid] = result.get(pid,0) + actual-target
    return result


def released(row, target, prior, actual, port):
    """Require same-stroke evidence of the original goal before it cleared."""
    return (row["motion"] == "aspirate" and row["motionPort"] == row["valvePort"] == port
            and row["requestedTargetUl"] == target and row["pumpMotion"] == 0
            and row["pumpPositionUl"] == row["pumpTargetUl"] == actual
            and 0 < prior < target and target-prior <= 3 and prior <= actual)
