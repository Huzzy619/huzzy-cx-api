"""The channel layer's Redis sockets must outlive its blocking reads.

redis-py 8 defaults socket_timeout to 5s, the same as channels_redis's 5s
BZPOPMIN wait, so an idle workspace socket could time out mid-read and the
consumer would crash with "Timeout reading from redis".
"""

import pytest
from channels_redis.core import RedisChannelLayer
from channels_redis.utils import create_pool

from config.channel_layer import channel_layer_hosts

pytestmark = pytest.mark.unit


def test_socket_timeout_outlasts_the_blocking_receive():
    (host,) = channel_layer_hosts("redis://redis:6379/0")
    connection = create_pool(host).make_connection()
    assert connection.socket_timeout > RedisChannelLayer.brpop_timeout


def test_keeps_the_redis_url_and_bounds_connect_time():
    (host,) = channel_layer_hosts("redis://redis:6379/3")
    pool = create_pool(host)
    assert pool.connection_kwargs["host"] == "redis"
    assert pool.connection_kwargs["db"] == 3
    assert pool.connection_kwargs["socket_connect_timeout"] == 5
