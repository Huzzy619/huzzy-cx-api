-- KEYS[1] presence hash, KEYS[2] queue ZSET, KEYS[3] voice lock
-- ARGV[1] agent id, ARGV[2] interaction id, ARGV[3] idle score
local locked = redis.call('GET', KEYS[3])
if locked ~= ARGV[2] then
    return 0
end
redis.call('DEL', KEYS[3])
redis.call('HSET', KEYS[1], 'state', 'available')
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[1])
return 1
