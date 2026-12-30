import colorsys
import math

from PIL import Image, ImageDraw

RESOLUTION = 512
# Drawn larger and then scaled down, for smooth edges.
OVERSAMPLING = 3
N_PETALS = 9


def rgb(hue, saturation, value):
    return tuple(
        round(255 * x) for x in colorsys.hsv_to_rgb(hue % 1, saturation, value)
    )


def draw_flower(hue, petal_length, petal_width):
    """
    Draw a flower seen from above.

    Parameters
    ----------

    hue : float
        The color of the petals, from 0 to 1 around the color circle.

    petal_length : float
        Length of the petals, as a proportion of the picture's width.

    petal_width : float
        Width of the petals, as a proportion of their length.
    """
    size = RESOLUTION * OVERSAMPLING
    image = Image.new("RGB", (size, size), "#e9f2e4")
    for ring, scale, value in ((0.5, 1.0, 0.82), (0.0, 0.8, 0.97)):
        length = petal_length * scale * size
        width = petal_width * length
        petal = Image.new("L", (size, size), 0)
        ImageDraw.Draw(petal).ellipse(
            [size / 2 - width / 2, size / 2 - length, size / 2 + width / 2, size / 2],
            fill=255,
        )
        color = Image.new("RGB", (size, size), rgb(hue, 0.62, value))
        for i in range(N_PETALS):
            angle = 360 * (i + ring) / N_PETALS
            image.paste(color, mask=petal.rotate(angle, resample=Image.BICUBIC))
    draw = ImageDraw.Draw(image)

    def dot(x, y, radius, fill):
        x, y, radius = size * (0.5 + x), size * (0.5 + y), size * radius
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=fill)

    dot(0, 0, 0.09, "#f0b429")
    for i in range(40):
        # A spiral of seeds, as in a sunflower.
        distance = 0.08 * math.sqrt(i / 40)
        dot(
            distance * math.cos(2.4 * i),
            distance * math.sin(2.4 * i),
            0.005,
            "#a86a12",
        )
    return image.resize((RESOLUTION, RESOLUTION), Image.LANCZOS)


def synth_stimulus(vector, output_path, chain_definition):
    """
    Synthesises a stimulus.

    Parameters
    ----------

    vector : list
        A vector of parameters as produced by the Gibbs sampler,
        for example:

        ::

            [0.9, 0.35, 0.5]

    output_path : str
        The output path for the generated file.

    chain_definition
        The chain's definition object.
    """
    assert len(vector) == 3

    hue, petal_length, petal_width = vector

    draw_flower(hue, petal_length, petal_width).save(f"{output_path}", format="PNG")
