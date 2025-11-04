# OpenAI Realtime API Migration Guide

## 🔍 Problem: High Latency with Current Setup

**Current Architecture (4+ seconds per interaction):**
```
User Speech → Deepgram STT (500-1000ms) → Text 
   → OpenAI GPT-4o (1500-2500ms) → Text 
   → OpenAI TTS (800-1500ms) → Audio → User
```

### Why is it slow?
1. **Three separate API calls** (network round trips)
2. **Sequential processing** (each step waits for the previous)
3. **Buffering delays** at each transition point

---

## ✅ Solution: OpenAI Realtime API

**New Architecture (1-1.5 seconds total):**
```
User Speech → OpenAI Realtime API (Voice-to-Voice) → Audio → User
```

### Why is it faster?
1. **Single WebSocket connection** (no multiple round trips)
2. **Streaming audio processing** (starts responding before you finish speaking)
3. **Integrated pipeline** (STT + LLM + TTS in one service)
4. **Server-side VAD** (voice activity detection) for instant turn-taking

---

## 📊 Performance Comparison

| Metric | Current (STT→LLM→TTS) | Realtime API |
|--------|----------------------|--------------|
| **First byte latency** | 500-1000ms | 200-400ms |
| **Full response time** | 4000-5000ms | 1000-1500ms |
| **Network round trips** | 3 | 1 |
| **Audio buffering** | High | Minimal |
| **Interruption handling** | Poor | Excellent |

---

## 🔄 Key Changes in Code

### 1. **Remove Separate STT/LLM/TTS** (agent.py lines 389-401)

**OLD:**
```python
session = AgentSession(
    stt=deepgram.STT(
        api_key=deepgram_api_key,
        model="nova-2-general",
    ),
    llm=OpenAIModel(
        model="gpt-4o",
        api_key=openai_api_key,
        temperature=0.2,
    ),
    tts=openai.TTS(
        voice="alloy",
        api_key=openai_api_key,
    ),
)
```

**NEW:**
```python
from livekit.plugins.openai.beta import realtime

realtime_model = realtime.RealtimeModel(
    api_key=openai_api_key,
    voice="alloy",
    temperature=0.2,
    instructions=_get_combined_instructions(),
    modalities=["audio", "text"],
    turn_detection=realtime.ServerVadOptions(
        threshold=0.5,
        prefix_padding_ms=300,
        silence_duration_ms=500,
    ),
)

realtime_session = realtime.RealtimeSession(
    model=realtime_model,
    tools=[create_order_tool],
)
```

### 2. **Simplified Agent Class**

**OLD:** Extended `Agent` class with custom `on_message`, `on_start`, timeout handling

**NEW:** Lightweight state manager - Realtime API handles conversation flow automatically

### 3. **Remove Deepgram Dependency**

You can remove:
```python
from livekit.plugins import deepgram
```

And remove `DEEPGRAM_API_KEY` from your environment variables.

---

## 🚀 Migration Steps

### Step 1: Check LiveKit Version
```bash
pip install --upgrade livekit-agents livekit-plugins-openai
```

Make sure you have:
- `livekit-agents >= 0.8.0`
- `livekit-plugins-openai >= 0.6.0`

### Step 2: Test the New Implementation

Run the new realtime version:
```bash
python agent_realtime.py
```

### Step 3: Compare Performance

Make test calls to both versions and measure:
- Time from end of speech to start of response
- Overall conversation fluidity
- Interruption handling quality

### Step 4: Deploy

Once satisfied, replace `agent.py` with the realtime version or update your deployment configuration.

---

## ⚙️ Configuration Options

### Voice Options
```python
voice="alloy"  # Options: alloy, echo, shimmer, nova, fable, onyx
```

### Turn Detection (Voice Activity Detection)
```python
turn_detection=realtime.ServerVadOptions(
    threshold=0.5,           # 0.0-1.0: Higher = more strict
    prefix_padding_ms=300,   # Include audio before speech starts
    silence_duration_ms=500, # Silence needed to end turn
)
```

**Tuning tips:**
- **Lower threshold** (0.3-0.4): More responsive, may cut off users
- **Higher threshold** (0.6-0.7): More patient, slight delay
- **Lower silence_duration_ms** (300-400ms): Faster turn-taking, riskier
- **Higher silence_duration_ms** (700-1000ms): Safer, but slower

### Temperature
```python
temperature=0.2  # 0.0-2.0: Lower = more consistent, Higher = more creative
```

---

## 🎯 Benefits of Realtime API

### 1. **Lower Latency**
- 60-70% reduction in response time
- Better conversational flow
- More natural interactions

### 2. **Better Interruption Handling**
- Users can interrupt the AI naturally
- No need to wait for full responses
- More human-like conversations

### 3. **Simplified Architecture**
- One service instead of three
- Fewer moving parts
- Easier to debug

### 4. **Cost Efficiency**
- Potentially lower costs (one API call vs three)
- Less bandwidth usage
- Reduced infrastructure complexity

### 5. **Future-Proof**
- OpenAI's latest voice technology
- Active development and improvements
- Better model updates

---

## 🐛 Potential Issues & Solutions

### Issue 1: Audio Quality
**Problem:** Voice sounds different from OpenAI TTS
**Solution:** Realtime API uses newer voice models - they may sound slightly different but are generally improved

### Issue 2: Tool Calling
**Problem:** Function tools don't work
**Solution:** Ensure tools are properly registered in `RealtimeSession`:
```python
realtime_session = realtime.RealtimeSession(
    model=realtime_model,
    tools=[create_order_tool],  # ✅ Add tools here
)
```

### Issue 3: Greeting Not Playing
**Problem:** Initial greeting doesn't work
**Solution:** With Realtime API, you can send an initial message:
```python
await realtime_session.start(room=ctx.room)
# Optionally send initial context or wait for user to speak first
```

### Issue 4: Environment Variable Updates
**Problem:** Missing API keys
**Solution:** Remove `DEEPGRAM_API_KEY` requirement, keep only:
- `OPENAI_API_KEY` ✅
- `TWILIO_ACCOUNT_SID` (for call termination)
- `TWILIO_AUTH_TOKEN` (for call termination)

---

## 📈 Expected Results

After migration, you should see:

| Metric | Before | After | Improvement |
|--------|--------|-------|-------------|
| Latency | ~4 seconds | ~1.2 seconds | **70% faster** |
| Interruption delay | 2-3 seconds | <500ms | **80% faster** |
| Network calls/turn | 3 | 1 | **66% reduction** |
| Code complexity | High | Low | Simpler |

---

## 🔗 References

- [OpenAI Realtime API Docs](https://platform.openai.com/docs/guides/realtime)
- [LiveKit Realtime Plugin](https://docs.livekit.io/agents/openai-realtime/)
- [LiveKit Agents Framework](https://docs.livekit.io/agents/)

---

## 💡 Next Steps

1. ✅ Review `agent_realtime.py` implementation
2. ✅ Test in development environment
3. ✅ Compare latency metrics
4. ✅ Fine-tune VAD parameters if needed
5. ✅ Deploy to production
6. ✅ Monitor performance and user feedback

---

**Questions?** Check the official docs or test both implementations side-by-side!




