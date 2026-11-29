"""The app's live fragments, read from `dumpsys activity <package>`. That output is a debugging aid whose format Android
does not promise, so this is the one place that depends on it."""

import re


def parse_activities(output):
    """One dict per activity: package, activity, pid, resumed, fragments, and `failure` if Android could not dump it."""
    activities = []
    current = None
    lines = output.split("\n")
    for i, line in enumerate(lines):
        head = re.match(r"\s*ACTIVITY ([\w.]+)/([\w.$]+) [0-9a-f]+ pid=(\d+)", line, re.A)
        if head:
            package, name, pid = head.groups()
            current = {
                "package": package,
                "activity": package + name if name.startswith(".") else name,
                "pid": int(pid),
                "resumed": False,
                "fragments": [],
            }
            activities.append(current)
            continue
        if not current:
            continue
        failure = re.match(r"\s*Failure while dumping the activity: (.*)", line)
        if failure:
            current["failure"] = failure[1].strip()
        if re.search(r"\bmResumed=true\b.*\bmStopped=false\b", line):
            current["resumed"] = True
        # "      HomeFragment{5a8766b} (uuid id=0x7f... tag=...)" followed by mFragmentId and mState.
        # The platform's own listing ("#0: ReportFragment{...}") does not match.
        fragment = re.match(r"(\s*)([A-Za-z_][\w$]*)\{[0-9a-f]+\}(?: \(.*\))?\s*$", line, re.A)
        if not fragment or i + 1 >= len(lines) or not re.match(r"\s*mFragmentId=", lines[i + 1]):
            continue
        state = None
        for following in lines[i + 2 : i + 6]:
            m = re.match(r"\s*mState=(-?\d+)", following)
            if m:
                state = int(m[1])
                break
        current["fragments"].append({"name": fragment[2], "indent": len(fragment[1]), "state": state, "resumed": state == 7})
    for activity in activities:
        _nest(activity["fragments"])
    return activities


def _nest(fragments):
    """Turn indentation into depth (0 = hosted by the activity)."""
    open_indents = []
    for f in fragments:
        indent = f.pop("indent")
        while open_indents and open_indents[-1] >= indent:
            open_indents.pop()
        f["depth"] = len(open_indents)
        open_indents.append(indent)


def dump_failure(output, activities):
    """Why a dump does not tell what these activities, one app's, are showing; None if it does."""
    cut = re.search(r"^\*\*\* SERVICE '\w+' DUMP TIMEOUT .*?EXPIRED", output, re.M)
    if cut:
        return "dumpsys ran out of time"
    if any(a["resumed"] for a in activities):
        return None  # the one showing was read; others do not matter
    return next((a["failure"] for a in activities if "failure" in a), None)


def summarize(activity):
    """What is showing: resumed fragments, with navigation containers left out. `screen` is the resumed ones that
    have no resumed fragment inside them."""
    all_fragments = activity["fragments"]

    def has_resumed_child(i):
        for child in all_fragments[i + 1 :]:
            if child["depth"] <= all_fragments[i]["depth"]:
                break
            if child["resumed"] and child["name"] != "NavHostFragment":
                return True
        return False

    resumed = []
    screen = []
    for i, f in enumerate(all_fragments):
        if not f["resumed"] or f["name"] == "NavHostFragment":
            continue
        resumed.append(f["name"])
        if not has_resumed_child(i):
            screen.append(f["name"])
    return {"resumed": resumed, "screen": screen}
