"""Pure helpers for interpreting specialist vocal model output names."""
from pathlib import Path

def resolve_vocal_pair(output_files, first_role, second_role):
    """Resolve a model's two outputs by filename, with documented-order fallback."""
    paths = [Path(value) for value in output_files]
    if len(paths) != 2:
        raise RuntimeError(
            f"Expected two {first_role}/{second_role} outputs, received {len(paths)}."
        )
    names = [path.stem.lower().replace("-", "_").replace(" ", "_") for path in paths]

    def find_role(tokens, exclude=None):
        for index, name in enumerate(names):
            if index != exclude and any(token in name for token in tokens):
                return index
        return None

    if first_role == "dry":
        first = find_role(("no_reverb", "noreverb", "dry", "vocals"))
        if first is not None and any(token in names[first] for token in ("no_dry", "nodry")):
            first = None
        second = find_role(("reverb", "wet", "instrumental", "no_dry", "nodry"), exclude=first)
    else:
        # UVR-MDX-NET Karaoke 2 labels the lead output "Vocals" and the
        # backing/harmony residual "Instrumental" when run on a vocal-only stem.
        first = find_role(("backing", "bgv", "back_vocal", "background", "instrumental"))
        second = find_role(("lead", "main_vocal", "main_vox", "vocals"), exclude=first)
    # The selected model's documented output order is used only when filenames
    # do not expose role labels. Never silently accept duplicate role matches.
    if first is None and second is None:
        # Both configured models publish their primary target first:
        # dry for De-Reverb, instrumental residual for Karaoke 2.
        first, second = 0, 1
    elif first is None:
        first = 1 - second
    elif second is None:
        second = 1 - first
    if first == second:
        raise RuntimeError(f"Could not distinguish the {first_role} and {second_role} outputs.")
    return paths[first], paths[second]
