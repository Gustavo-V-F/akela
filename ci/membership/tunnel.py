"""A path between a Location and the cloud that only the Location opens (ADR-0003). Feasibility test.

Each machine keeps a few idle connections to the cloud's gateway. When the Cloud Node connects to a
machine's Raft address, which the gateway answers, the gateway passes the bytes over one of them.

    tunnel.py gateway GATEWAY MACHINE...
    tunnel.py machine GATEWAY MACHINE
"""

import asyncio
import sys

RAFT, TUNNEL, IDLE = 4002, 4100, 4


async def copy(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def join(a, b):
    await asyncio.gather(copy(a[0], b[1]), copy(b[0], a[1]))


async def gateway(address, machines):
    idle = {machine: asyncio.Queue() for machine in machines}

    async def from_machine(reader, writer):
        machine = (await reader.readline()).decode().strip()
        idle[machine].put_nowait((reader, writer))

    def to_machine(machine):
        async def from_cloud_node(reader, writer):
            try:
                async with asyncio.timeout(5):
                    tunnel = await idle[machine].get()
                    while tunnel[0].at_eof():
                        tunnel = await idle[machine].get()
            except TimeoutError:
                writer.close()
                return
            tunnel[1].write(b"!")
            await join((reader, writer), tunnel)

        return from_cloud_node

    await asyncio.start_server(from_machine, address, TUNNEL)
    for machine in machines:
        await asyncio.start_server(to_machine(machine), machine, RAFT)
    await asyncio.Event().wait()


async def machine(address, own):
    async def serve(tunnel):
        try:
            await join(tunnel, await asyncio.open_connection(own, RAFT))
        except OSError:
            tunnel[1].close()

    async def stay_connected():
        serving = set()
        while True:
            try:
                tunnel = await asyncio.open_connection(address, TUNNEL)
                tunnel[1].write(f"{own}\n".encode())
                await tunnel[0].readexactly(1)
                task = asyncio.create_task(serve(tunnel))
                serving.add(task)
                task.add_done_callback(serving.discard)
            except (OSError, asyncio.IncompleteReadError):
                await asyncio.sleep(0.5)

    await asyncio.gather(*(stay_connected() for _ in range(IDLE)))


if __name__ == "__main__":
    role, address, *machines = sys.argv[1:]
    asyncio.run(gateway(address, machines) if role == "gateway" else machine(address, *machines))
