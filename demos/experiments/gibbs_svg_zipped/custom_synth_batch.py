import os

from psynet.media import make_batch_file


def draw_pattern(hue, roundness, angle):
    """
    Draw a pattern of tiles.

    Parameters
    ----------

    hue : float
        The color of the tiles, in degrees around the color circle.

    roundness : float
        From 0, for squares, to 1, for circles.

    angle : float
        How far each tile is turned, in degrees.
    """
    tiles = "".join(
        f'<rect x="-27" y="-27" width="54" height="54" rx="{27 * roundness:.1f}" '
        f'transform="translate({40 + 80 * x} {40 + 80 * y}) '
        f'rotate({angle * (1 if (x + y) % 2 else -1):.1f})" '
        f'fill="hsl({hue + 40 * ((x + 2 * y) % 3):.0f}, 68%, 56%)"/>'
        for x in range(4)
        for y in range(4)
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 320" width="100%">'
        f'<rect width="320" height="320" fill="hsl({hue:.0f}, 45%, 93%)"/>{tiles}</svg>'
    )


def synth_batch(vector, output_path, chain_definition):
    """
    Creates a set of stimuli based on given parameters.

    Parameters
    ----------

    vector : list
        A list of vectors of parameters as produced by the Gibbs sampler,
        for example:

        ::

            [ [200, 0.5, 0], [200, 0.5, 20], [200, 0.5, 40] ]

    output_path : str
        The output path for the generated file.

    chain_definition
        The chain's definition object.
    """
    n_stimuli = len(vector)

    temp_dir = os.path.dirname(output_path)
    individual_stimuli_dir = os.path.join(temp_dir, "individual_stimuli")
    if os.path.isdir(individual_stimuli_dir):
        pass
    else:
        os.mkdir(individual_stimuli_dir)

    ids = [f"slider_stimulus_{_i}" for _i, _ in enumerate(range(n_stimuli))]
    files = [f"{_id}{'.svg'}" for _id in ids]
    paths = [os.path.join(individual_stimuli_dir, _file) for _file in files]

    for index in range(n_stimuli):
        updated_vector = vector[index]
        svg = draw_pattern(*updated_vector)

        with open(f"{paths[index]}", "w") as file:
            file.write(f"{svg}")
            file.flush()

    make_batch_file(paths, output_path)
