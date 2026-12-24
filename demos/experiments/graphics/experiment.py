import psynet.experiment
from psynet.asset import LocalStorage, S3Storage  # noqa
from psynet.graphics import (
    Animation,
    Circle,
    Ellipse,
    Frame,
    GraphicControl,
    GraphicPrompt,
    Image,
    Path,
    Rectangle,
    Text,
)
from psynet.modular_page import (
    AudioMeterControl,
    AudioRecordControl,
    ModularPage,
    Prompt,
)
from psynet.page import DebugResponsePage, InfoPage
from psynet.timeline import MediaSpec, Timeline


class Exp(psynet.experiment.Experiment):
    label = "Graphics demo"

    # asset_storage = S3Storage("psynet-tests", "graphics")

    timeline = Timeline(
        InfoPage(
            "Graphic components provide a way to display interactive visual animations to the participant.",
            time_estimate=5,
        ),
        ModularPage(
            "graphic",
            prompt=GraphicPrompt(
                text="This GraphicPrompt illustrates some of the different kinds of geometric objects.",
                dimensions=[100, 100],
                viewport_width=0.8,
                frames=[
                    Frame(
                        [
                            Path(
                                "triangle",
                                "M50,14 L14,54 L86,54 z",
                                attributes={
                                    "fill": "#e5484d",
                                    "stroke": "#e5484d",
                                    "stroke-width": 7,
                                    "stroke-linejoin": "round",
                                },
                            ),
                            Circle(
                                "circle",
                                20,
                                74,
                                radius=8,
                                attributes={"fill": "#3e7bfa", "stroke": "none"},
                                animations=[
                                    Animation(
                                        {"cx": 80}, duration=0.7, easing="bounce"
                                    ),
                                    Animation(
                                        {"cx": 20}, duration=1.2, easing="ease-out"
                                    ),
                                ],
                                loop_animations=True,
                            ),
                            Ellipse(
                                "ellipse",
                                50,
                                38,
                                radius_x=10,
                                radius_y=6,
                                attributes={"fill": "#f5b82e", "stroke": "none"},
                            ),
                            Rectangle(
                                "rectangle",
                                10,
                                84,
                                width=80,
                                height=6,
                                corner_radius=3,
                                attributes={"fill": "#c3c6cf", "stroke": "none"},
                            ),
                        ]
                    )
                ],
            ),
            time_estimate=5,
        ),
        ModularPage(
            "graphic",
            prompt=Prompt(
                text="This is an example of a GraphicControl. Click on one of the objects to continue to the next page.",
            ),
            control=GraphicControl(
                dimensions=[100, 100],
                viewport_width=0.8,
                frames=[
                    Frame(
                        [
                            Text(
                                "title",
                                "PsyNet is great!",
                                x=50,
                                y=20,
                                click_to_answer=True,
                                persist=True,
                                attributes={"fill": "#3e7bfa"},
                                animations=[
                                    Animation({"fill": "#e5484d"}, duration=0.6),
                                    Animation({"fill": "#3e7bfa"}, duration=0.6),
                                ],
                                loop_animations=True,
                            ),
                            Image(
                                "logo",
                                media_id="logo",
                                x=10,
                                y=40,
                                width=75,
                                click_to_answer=True,
                                animations=[
                                    Animation(
                                        {"x": 5, "y": 45, "width": 60}, duration=0.25
                                    ),
                                    Animation(
                                        {"x": 15, "y": 50, "width": 90}, duration=0.25
                                    ),
                                    Animation(
                                        {"x": 5, "y": 55, "width": 60}, duration=0.25
                                    ),
                                    Animation(
                                        {"x": 10, "y": 60, "width": 76}, duration=0.25
                                    ),
                                ],
                            ),
                        ],
                        duration=1,
                    ),
                    Frame(
                        [
                            Image(
                                "logo",
                                media_id="logo",
                                x=10,
                                y=60,
                                width=75,
                                click_to_answer=True,
                                animations=[
                                    Animation(
                                        {"y": 40, "transform": "r180"}, duration=0.5
                                    ),
                                    Animation(
                                        {"y": 40, "transform": "r0"}, duration=0.5
                                    ),
                                ],
                            )
                        ],
                        duration=1,
                    ),
                ],
                loop=True,
                media=MediaSpec(image=dict(logo="/static/logo.svg")),
            ),
            time_estimate=5,
        ),
        DebugResponsePage(),
        ModularPage(
            "audio",
            prompt=GraphicPrompt(
                text="This GraphicPrompt has synchronized audio.",
                dimensions=[100, 100],
                viewport_width=0.8,
                frames=[
                    Frame(
                        [
                            Text(
                                "title",
                                "Beer!",
                                x=50,
                                y=30,
                                attributes={"fill": "#3e7bfa"},
                            )
                        ],
                        duration=1,
                        audio_id="bier",
                    ),
                    Frame(
                        [
                            Text(
                                "title",
                                "Beer!",
                                x=50,
                                y=60,
                                attributes={"fill": "#e5484d"},
                            )
                        ],
                        duration=1,
                        audio_id="bier",
                    ),
                ],
                loop=True,
                media=MediaSpec(audio={"bier": "/static/bier.wav"}),
            ),
            time_estimate=5,
        ),
        ModularPage(
            "graphic",
            prompt=GraphicPrompt(
                text="This GraphicPrompt illustrates different font sizes.",
                dimensions=[300, 100],
                viewport_width=0.6,
                frames=[
                    Frame(
                        [
                            Text(
                                "big",
                                "Big text",
                                x=150,
                                y=30,
                                attributes={"font-size": 30},
                            ),
                            Text(
                                "small",
                                "Small text",
                                x=150,
                                y=70,
                                attributes={"font-size": 10},
                            ),
                        ]
                    )
                ],
            ),
            time_estimate=5,
        ),
        ModularPage(
            "graphic",
            prompt=GraphicPrompt(
                text="This page contains both a GraphicPrompt and a GraphicControl.",
                dimensions=[300, 100],
                viewport_width=0.6,
                frames=[
                    Frame(
                        [Text("question", "What's up? Click to answer.", x=150, y=50)]
                    )
                ],
            ),
            control=GraphicControl(
                dimensions=[300, 100],
                viewport_width=0.6,
                frames=[
                    Frame(
                        [
                            Text(
                                "not_much",
                                "Not much.",
                                x=150,
                                y=20,
                                click_to_answer=True,
                            ),
                            Text("lots", "Lots.", x=150, y=80, click_to_answer=True),
                        ]
                    )
                ],
            ),
            time_estimate=5,
        ),
        DebugResponsePage(),
        ModularPage(
            "audio_meter",
            """
            We will now demonstrate audio recording coupled with a Graphic Prompt.
            First we need to enable your sound recorder.
            """,
            AudioMeterControl(calibrate=False),
            time_estimate=5,
        ),
        ModularPage(
            "audio_record",
            prompt=GraphicPrompt(
                text="This example shows how the GraphicPrompt can be used to trigger timing in the Control object.",
                dimensions=[100, 100],
                viewport_width=0.4,
                frames=[
                    Frame([Text("num_3", "3", 50, 50)], duration=1),
                    Frame([Text("num_2", "2", 50, 50)], duration=1),
                    Frame([Text("num_1", "1", 50, 50)], duration=1),
                    Frame(
                        [Text("sing", "Sing!", 50, 50)],
                        duration=2,
                        activate_control_response=True,
                    ),
                    Frame([Text("stop", "Stop.", 50, 50)], duration=None),
                ],
                prevent_control_response=True,
            ),
            control=AudioRecordControl(
                duration=2,
                bot_response_media="example_recordings/example_recording.wav",
            ),
            time_estimate=6,
        ),
    )
