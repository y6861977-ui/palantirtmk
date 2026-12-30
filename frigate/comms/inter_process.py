"""Facilitates communication between processes."""

import logging
import multiprocessing as mp
import threading
from collections.abc import Callable
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

import zmq
from zmq.utils import jsonapi

from frigate.comms.base_communicator import Communicator

logger = logging.getLogger(__name__)

SOCKET_REP_REQ = "ipc:///tmp/cache/comms"
EMPTY_REPLY = b"[]"


class InterProcessCommunicator(Communicator):
    def __init__(self) -> None:
        # bound eagerly so subprocesses starting before start_communicators()
        # can still connect; their requests queue in zmq until the reader runs
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.REP)
        self.socket.bind(SOCKET_REP_REQ)
        self.stop_event: MpEvent = mp.Event()
        self.reader_thread: threading.Thread | None = None

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        """There is no communication back to the processes."""
        pass

    def subscribe(self, receiver: Callable) -> None:
        self._dispatcher = receiver

    def start(self) -> None:
        self.reader_thread = threading.Thread(target=self.read)
        self.reader_thread.start()

    def read(self) -> None:
        while not self.stop_event.is_set():
            while True:  # load all messages that are queued
                has_message, _, _ = zmq.select([self.socket], [], [], 1)

                if not has_message:
                    break

                try:
                    message = self.socket.recv(flags=zmq.NOBLOCK)
                    self.socket.send(self._answer(message))
                except zmq.ZMQError:
                    break

    def _answer(self, message: bytes) -> bytes:
        """Handle a request. Never raises: REP owes a reply to every request."""
        topic: Any = "unknown"

        try:
            raw = jsonapi.loads(message)

            if not isinstance(raw, list):
                logger.warning("Received unexpected data type over IPC: %s", type(raw))
                return EMPTY_REPLY

            (topic, value) = raw
            response = self._dispatcher(topic, value)
            return EMPTY_REPLY if response is None else jsonapi.dumps(response)
        except Exception:
            logger.exception("Error handling IPC topic %s", topic)
            return EMPTY_REPLY

    def stop(self) -> None:
        self.stop_event.set()
        if self.reader_thread is not None:
            self.reader_thread.join()
        self.socket.close(linger=0)
        self.context.destroy(linger=0)


class InterProcessRequestor:
    """Simplifies sending data to InterProcessCommunicator and getting a reply."""

    def __init__(self) -> None:
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.REQ)
        self.socket.connect(SOCKET_REP_REQ)
        self.lock = threading.Lock()

    def send_data(self, topic: str, data: Any) -> Any:
        """Sends data and then waits for reply."""
        with self.lock:
            try:
                self.socket.send_json((topic, data))
                return self.socket.recv_json()
            except zmq.ZMQError:
                return ""

    def stop(self) -> None:
        self.socket.close(linger=0)
        self.context.destroy(linger=0)
