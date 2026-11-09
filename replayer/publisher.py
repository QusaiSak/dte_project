"""MQTT connection used by the replayer."""
import json
import threading
import time

import paho.mqtt.client as mqtt

from replayer.streams import Message

# A lost reading only delays a signal by one step; a lost status event would leave the state machine wrong.
SCADA_QOS = 0
STATUS_QOS = 1


class Publisher:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.failed = 0
        self._last = {}
        self._connected = threading.Event()
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="kelmarsh-replayer")
        self._client.on_connect = self._on_connect

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"Broker refused the connection: {reason_code}", flush=True)
        else:
            self._connected.set()

    def connect(self, attempts: int = 30, delay: float = 2.0) -> None:
        """Connect, retrying while the broker is still starting."""
        for attempt in range(1, attempts + 1):
            try:
                self._client.connect(self.host, self.port)
                break
            except OSError as error:
                if attempt == attempts:
                    raise
                print(f"Broker {self.host}:{self.port} not reachable ({error}), retrying", flush=True)
                time.sleep(delay)
        self._client.loop_start()
        if not self._connected.wait(timeout=30):
            self._client.loop_stop()
            raise ConnectionError(f"No connection to broker {self.host}:{self.port}")

    def publish(self, message: Message) -> None:
        qos = STATUS_QOS if message.topic.endswith("/status") else SCADA_QOS
        info = self._client.publish(message.topic, json.dumps(message.payload), qos=qos)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            self.failed += 1
        else:
            self._last[qos] = info

    def close(self, timeout: float = 30.0) -> None:
        """Wait until the last messages have left, then disconnect."""
        for info in self._last.values():
            info.wait_for_publish(timeout)
        self._client.disconnect()
        self._client.loop_stop()
