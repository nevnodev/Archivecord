"""When automatic backups run, and when they say something. Everything here works on a server's saved settings."""
WEEK = 7 * 24 * 3600
RETRIES = (3600, 6 * 3600)  # Waits after the first failures, which stay silent. After that it tries once a day.
DAY = 24 * 3600


def due(place):
    """The time the next automatic backup should start, or None if they are off."""
    auto = place.get("auto")
    if not auto:
        return None
    return auto["retry"] if "retry" in auto else place["last_run"] + WEEK if place.get("last_run") else 0


def succeeded(place, now):
    """Any finished run counts, so the next automatic one comes a week after it."""
    place["last_run"] = int(now)
    if place.get("auto"):
        place["auto"] = {"on": True}


def failed(place, now, needs_person, automatic=True):
    """Plans the next try. Returns True if people should hear about it now."""
    auto = place.get("auto")
    if not automatic:
        if auto:
            auto["told"] = int(now)  # The person who started the run gets the message.
        return True
    if not auto:  # Switched off during the run.
        return False
    tries = auto["tries"] = auto.get("tries", 0) + 1
    auto["retry"] = int(now) + (RETRIES[tries - 1] if tries <= len(RETRIES) else DAY)
    return (needs_person or tries > len(RETRIES)) and tell(place, now)


def tell(place, now):
    """True at most once a week, so a lasting problem is repeated but never floods the channel."""
    auto = place["auto"]
    if now - auto.get("told", 0) < WEEK:
        return False
    auto["told"] = int(now)
    return True
