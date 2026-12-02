import chainlit as cl


@cl.on_chat_start
async def on_start():
    await cl.Message(
        content="Custom elements using zod",
        elements=[
            cl.CustomElement(name="ZodDefault"),
            cl.CustomElement(name="ZodV3"),
            cl.CustomElement(name="ZodV4"),
        ],
    ).send()
