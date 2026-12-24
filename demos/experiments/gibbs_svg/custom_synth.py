def draw_ball(hue, height, duration):
    """
    Draw a ball that bounces.

    Parameters
    ----------

    hue : float
        The color of the ball, in degrees around the color circle.

    height : float
        How high the ball bounces, from 0 to 1.

    duration : float
        How long one bounce takes, in seconds.
    """
    floor = 252
    top = floor - 190 * height
    # Up and down again, slowest at the top.
    timing = (
        f'dur="{duration:.3f}s" repeatCount="indefinite" calcMode="spline" '
        'keyTimes="0;0.5;1" keySplines="0.2 0.7 0.4 1;0.6 0 0.8 0.3"'
    )
    # The shadow shrinks while the ball is up.
    small = 1 - 0.55 * height
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 320" width="100%">'
        f'<rect width="320" height="320" fill="hsl({hue:.0f}, 45%, 92%)"/>'
        f'<path d="M0 262h320v58H0z" fill="hsl({hue:.0f}, 35%, 84%)"/>'
        f'<ellipse cx="160" cy="288" rx="44" ry="9" fill="hsl({hue:.0f}, 30%, 60%)">'
        f'<animate attributeName="rx" values="44;{44 * small:.1f};44" {timing}/>'
        "</ellipse>"
        f'<g><animateTransform attributeName="transform" type="translate" '
        f'values="0 0;0 {top - floor:.1f};0 0" {timing}/>'
        f'<circle cx="160" cy="{floor - 6}" r="40" fill="hsl({hue:.0f}, 72%, 55%)"/>'
        f'<ellipse cx="146" cy="{floor - 24}" rx="13" ry="8" fill="#fff" opacity=".55" '
        f'transform="rotate(-30 146 {floor - 24})"/></g>'
        "</svg>"
    )


def synth_stimulus(vector, output_path, chain_definition):
    """
    Synthesises a stimulus.

    Parameters
    ----------

    vector : list
        A vector of parameters as produced by the Gibbs sampler,
        for example:

        ::

            [200, 0.5, 1.2]

    output_path : str
        The output path for the generated file.

    chain_definition
        The chain's definition object.
    """
    assert len(vector) == 3

    hue, height, duration = vector

    with open(output_path, "x") as file:
        file.write(draw_ball(hue, height, duration))
