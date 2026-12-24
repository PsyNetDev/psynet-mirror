# Note: this implementation assumes ffmpeg is installed
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw

RESOLUTION = 480
STIM_LEN_S = 3


def draw_rings(color, other_color):
    """Rings in alternating colors, which swap when the two pictures alternate."""
    image = Image.new("RGB", (RESOLUTION, RESOLUTION), color)
    draw = ImageDraw.Draw(image)
    middle = RESOLUTION / 2
    for i, radius in enumerate((0.42, 0.28, 0.14)):
        radius *= RESOLUTION
        draw.ellipse(
            [middle - radius, middle - radius, middle + radius, middle + radius],
            fill=color if i % 2 else other_color,
        )
    return image


def synth_stimulus(vector, output_path, chain_definition):
    """
    Synthesises a stimulus.

    Parameters
    ----------

    vector : list
        A vector of parameters as produced by the Gibbs sampler,
        for example:

        ::

            [0, 0, 112, 0, 152, 112, 0.5, 0.2]

    output_path : str
        The output path for the generated file.

    chain_definition
        The chain's definition object.
    """
    assert len(vector) == 8

    r1, g1, b1, r2, g2, b2, dur1, dur2 = vector
    durations = [dur1, dur2]
    assert sum(durations) < STIM_LEN_S

    with tempfile.TemporaryDirectory() as out_dir:
        colors = [
            tuple(round(x) for x in color) for color in ([r1, g1, b1], [r2, g2, b2])
        ]
        for i in range(2):
            # Create image
            draw_rings(colors[i], colors[1 - i]).save(f"{out_dir}/img{i + 1}.jpg")

            # Convert to still
            subprocess.call(
                f"ffmpeg -y -loop 1 -i {out_dir}/img{i + 1}.jpg -c:v libx264 -t {durations[i]} -pix_fmt yuv420p -vf scale=480:480 {out_dir}/out{i + 1}.mp4",
                shell=True,
            )

        subprocess.call(
            f"cd {out_dir};for f in *.mp4; do echo \"file '$f'\" >> videos.txt; done",
            shell=True,
        )
        subprocess.call(
            f"cd {out_dir};ffmpeg -f concat -i {out_dir}/videos.txt -c copy {out_dir}/comb.mp4",
            shell=True,
        )

        repetitions = int(STIM_LEN_S // (dur1 + dur2))
        subprocess.call(
            f"ffmpeg -stream_loop {repetitions} -i {out_dir}/comb.mp4 -c copy {output_path}.mp4",
            shell=True,
        )
        shutil.move(f"{output_path}.mp4", output_path)
