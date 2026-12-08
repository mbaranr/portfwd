import asyncio

from conftest import wait_for

from portfwd.app import PortfwdApp
from portfwd.core import Forward


def test_add_toggle_delete(make_manager, fake_ssh, free_port):
    m = make_manager(fake_ssh)
    ports = [free_port(), free_port()]

    async def go():
        app = PortfwdApp(m)
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.press("a")
            screen = app.screen
            screen.query_one("#host").value = "compute1"
            screen.query_one("#ports").value = f"{ports[0]}, {ports[1]}"
            await pilot.click("#save")
            await pilot.pause()

            assert [f.local_port for f in m.forwards] == ports
            assert wait_for(lambda: all(m.status(f.id).state == "up" for f in m.forwards))

            await pilot.press("space")  # stop the first one
            assert m.status(m.forwards[0].id).state == "stopped"
            await pilot.press("space")
            assert m.status(m.forwards[0].id).state in ("starting", "up")

            await pilot.press("x")
            assert all(m.status(f.id).state == "stopped" for f in m.forwards)

            await pilot.press("d", "y")
            await pilot.pause()
            assert [f.local_port for f in m.forwards] == ports[1:]

    asyncio.run(go())


def test_edit_and_bad_input(make_manager, free_port):
    m = make_manager()
    f = m.add(Forward("compute1", free_port(), 80))

    async def go():
        app = PortfwdApp(m)
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.press("e")
            app.screen.query_one("#ports").value = "1,2"
            await pilot.click("#save")
            await pilot.pause()
            assert "single port" in str(app.screen.query_one("#error").render())

            ports_input = app.screen.query_one("#ports")
            ports_input.value = "9123:81"
            ports_input.focus()
            await pilot.press("enter")  # Enter in any field saves too
            await pilot.pause()
            assert (m.get(f.id).local_port, m.get(f.id).remote_port) == (9123, 81)

    asyncio.run(go())
