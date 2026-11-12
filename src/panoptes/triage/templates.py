"""What an issue says when no model is asked: the hard rules, which alert whatever a model would
say, are described here in Panoptes's own words from what the observation recorded."""

from panoptes.triage.response import CAUSE_LIMIT, NEXT_STEP_LIMIT, SUMMARY_LIMIT, tidy

_ABOUT = {
    "obs:restart_loop": (
        "The container keeps restarting.",
        "A container that restarts this often is usually failing as it starts, from a "
        "configuration that is wrong, a dependency that is missing or a recent change to its "
        "image.",
        "Read the end of its log and its exit code, then look at what changed just before it "
        "began (the image, the configuration, the files it mounts) and put that right.",
    ),
    "obs:oom_killed": (
        "The container was stopped for running out of memory.",
        "The container used more memory than it is allowed, or the host ran out of it, so the "
        "kernel stopped it.",
        "Check its memory limit and what it was doing. Raise the limit or fix the leak, and look "
        "at the host's memory if other containers were stopped too.",
    ),
    "obs:unhealthy": (
        "The container is unhealthy.",
        "The container's own health check is failing, so the service inside is probably not "
        "answering even though the container is running.",
        "Run the health check by hand from inside the container, read its log for the error, "
        "and check what the service depends on.",
    ),
    "obs:unreachable": (
        "A source cannot be reached.",
        "The host, the Docker socket or the service that Panoptes reads this source from is not "
        "answering, so nothing on it is being watched.",
        "Check that the machine is up and on the network, that the address and port are right, "
        "and that nothing such as a firewall or a changed socket permission is in the way.",
    ),
}

_GENERAL_NEXT_STEP = (
    "Look at the stream's recent log and at what changed shortly before this began, then decide "
    "what needs doing."
)


def hard_rule_summary(key: str, title: str, detail: str) -> tuple[str, str, str]:
    """The summary, likely cause and next step of an observation, from its key, title and detail."""
    summary, cause, next_step = _ABOUT.get(key, (title, "", _GENERAL_NEXT_STEP))
    return (
        tidy(summary, SUMMARY_LIMIT),
        tidy(f"{detail} {cause}", CAUSE_LIMIT),
        tidy(next_step, NEXT_STEP_LIMIT),
    )
