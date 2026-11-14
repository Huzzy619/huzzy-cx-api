-- KEYS[1] presence hash, KEYS[2] queue ZSET, KEYS[3] voice lock
-- ARGV[1] agent id, ARGV[2] interaction id, ARGV[3] lock ttl seconds
local state = redis.call('HGET', KEYS[1], 'state')
if state ~= 'available' then
    return {0, 'AGENT_NOT_AVAILABLE'}
end
local locked = redis.call('GET', KEYS[3])
if locked and locked ~= '' then
    return {0, 'VOICE_CAPACITY_EXCEEDED'}
end
redis.call('SET', KEYS[3], ARGV[2], 'EX', tonumber(ARGV[3]))
redis.call('HSET', KEYS[1], 'state', 'ringing')
redis.call('HINCRBY', KEYS[1], 'version', 1)
redis.call('ZREM', KEYS[2], ARGV[1])
return {1, 'RESERVATION_ACQUIRED'}
