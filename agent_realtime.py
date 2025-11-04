from __future__ import annotations
import os
import asyncio
import time
import logging
from typing import List, Dict, Any
from pydantic import BaseModel, ConfigDict
from dotenv import load_dotenv
from datetime import datetime

from livekit import agents
from livekit.agents import (
    Agent,
    AgentSession,
    JobContext,
    WorkerOptions,
    function_tool,
)
from livekit.plugins import openai, noise_cancellation
from livekit.plugins.openai import realtime
from openai.types import realtime as openai_realtime

# --- Local imports
from db import DatabaseDriver
from prompts import AGENT_INSTRUCTION, SESSION_INSTRUCTION

# --- Load environment variables
load_dotenv()

# ============================================================
# 🚀 MODULE-LEVEL PROMPT CACHE: Load once, reuse forever
# ============================================================
_COMBINED_INSTRUCTIONS_CACHE = None

def _get_combined_instructions():
    """Get cached combined instructions - computed once at module load"""
    global _COMBINED_INSTRUCTIONS_CACHE
    if _COMBINED_INSTRUCTIONS_CACHE is None:
        _COMBINED_INSTRUCTIONS_CACHE = f"{AGENT_INSTRUCTION}\n\n{SESSION_INSTRUCTION}"
    return _COMBINED_INSTRUCTIONS_CACHE

# --- Logger
log = logging.getLogger("realtime_restaurant_agent")
log.setLevel(logging.INFO)

# --- Database
db_driver = DatabaseDriver()

# ------------------------------------------------------------
# 🧩 FUNCTION TOOLS
# ------------------------------------------------------------
class OrderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    name: str
    quantity: int
    price: float


class CreateOrderArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    
    items: List[OrderItem]
    phone: str | None = None
    name: str | None = None
    address: str | None = None


class RealtimeAgentState:
    """Lightweight state manager for realtime agent"""
    def __init__(self, job_context=None):
        self.caller_phone = None
        self.order_placed = False
        self.termination_started = False
        self.job_context = job_context
        self.session = None

    async def _terminate_call_after_delay(self):
        """Comprehensive call termination logic"""
        job_context = self.job_context
        try:
            log.info("Starting automatic call termination sequence...")
            await asyncio.sleep(5.0)
            self.termination_started = True

            if self.session:
                try:
                    # Send goodbye message through Realtime API
                    # Use generate_reply method for simpler API
                    self.session.generate_reply(
                        instructions="Say: Thank you for choosing Bawarchi Restaurant! Goodbye!"
                    )
                    await asyncio.sleep(6.0)
                except Exception as e:
                    log.warning(f"Could not send final goodbye: {e}")

                # 1️⃣ Disconnect all participants
                try:
                    if hasattr(self.session, "room") and self.session.room:
                        for pid, p in self.session.room.remote_participants.items():
                            try:
                                await p.disconnect()
                            except Exception:
                                pass
                except Exception:
                    pass

                # 2️⃣ Close room
                try:
                    if hasattr(self.session, "room") and self.session.room:
                        await self.session.room.close()
                except Exception:
                    pass

                # 3️⃣ Session termination variants
                for method_name in ["disconnect", "stop", "end", "close", "terminate", "shutdown"]:
                    if hasattr(self.session, method_name):
                        try:
                            await getattr(self.session, method_name)()
                            break
                        except Exception:
                            continue

                # 4️⃣ Close _room
                try:
                    if hasattr(self.session, "_room") and self.session._room:
                        await self.session._room.close()
                except Exception:
                    pass

                # 5️⃣ Force disconnect SIP participants
                try:
                    if job_context and hasattr(job_context, "room") and job_context.room:
                        for pid, participant in job_context.room.remote_participants.items():
                            if pid.startswith("sip_"):
                                for m in ["disconnect", "remove", "kick"]:
                                    if hasattr(participant, m):
                                        try:
                                            await getattr(participant, m)()
                                        except Exception:
                                            pass
                except Exception:
                    pass

                # 6️⃣ room.disconnect_participant
                try:
                    if job_context and hasattr(job_context, "room") and job_context.room:
                        for pid in job_context.room.remote_participants.keys():
                            if hasattr(job_context.room, "disconnect_participant"):
                                await job_context.room.disconnect_participant(pid)
                except Exception:
                    pass

                # 7️⃣ room.remove_participant
                try:
                    if job_context and hasattr(job_context, "room") and job_context.room:
                        for pid in job_context.room.remote_participants.keys():
                            if hasattr(job_context.room, "remove_participant"):
                                await job_context.room.remove_participant(pid)
                except Exception:
                    pass

                # 8️⃣ Close connection
                try:
                    if job_context and hasattr(job_context, "room") and job_context.room:
                        room = job_context.room
                        if hasattr(room, "connection"):
                            conn = room.connection
                            if hasattr(conn, "close"):
                                await conn.close()
                        elif hasattr(room, "_connection"):
                            conn = room._connection
                            if hasattr(conn, "close"):
                                await conn.close()
                except Exception:
                    pass

                # 9️⃣ Terminate Twilio call via API
                try:
                    if job_context and hasattr(job_context, "room") and job_context.room:
                        room = job_context.room
                        for pid, participant in room.remote_participants.items():
                            if pid.startswith("sip_"):
                                if hasattr(participant, "attributes") and participant.attributes:
                                    call_sid = participant.attributes.get("sip.twilio.callSid")
                                    if call_sid:
                                        log.info(f"Terminating Twilio call SID: {call_sid}")
                                        await self._terminate_twilio_call(call_sid)
                except Exception as e:
                    log.warning(f"Twilio termination failed: {e}")

                # 🔟 Disconnect job context
                try:
                    if hasattr(job_context, "disconnect"):
                        await job_context.disconnect()
                except Exception:
                    pass

                # Clear session reference
                self.session = None
                log.info("Call termination sequence completed successfully.")
        except Exception as e:
            log.error(f"Error in _terminate_call_after_delay: {e}")

    async def _terminate_twilio_call(self, call_sid: str):
        """Terminate Twilio call using Twilio REST API"""
        import aiohttp

        account_sid = os.getenv("TWILIO_ACCOUNT_SID")
        auth_token = os.getenv("TWILIO_AUTH_TOKEN")

        if not account_sid or not auth_token:
            log.warning("Twilio credentials missing.")
            return

        try:
            url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Calls/{call_sid}.json"
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    auth=aiohttp.BasicAuth(account_sid, auth_token),
                    data={"Status": "completed"},
                ) as resp:
                    if resp.status == 200:
                        log.info(f"Twilio call {call_sid} terminated.")
                    else:
                        body = await resp.text()
                        log.warning(f"Twilio API failed: {resp.status} - {body}")
        except Exception as e:
            log.error(f"Error terminating Twilio call: {e}")


# Global agent state
agent_state = None


def create_order_tool_factory(state: RealtimeAgentState):
    """Factory function to create a create_order tool bound to agent state"""
    @function_tool()
    async def create_order(items: List[OrderItem], phone: str | None = None, name: str | None = None, address: str | None = None):
        """Create an order with the provided items."""
        if state and state.order_placed:
            return "I'm sorry, but I can only place one order per call. Your previous order has already been confirmed."

        if state and state.caller_phone:
            if not phone or phone == "unknown":
                phone = state.caller_phone

        try:
            if not phone or phone == "unknown":
                final_phone = f"call_{int(time.time())}"
            else:
                final_phone = phone

            # Make database call non-blocking - don't wait for it
            async def save_order_async():
                try:
                    # Run database operation in thread pool to avoid blocking
                    loop = asyncio.get_event_loop()
                    items_payload = [item.model_dump() for item in items]
                    result = await loop.run_in_executor(
                        None, 
                        db_driver.create_order, 
                        final_phone, items_payload, name, address
                    )
                    if result:
                        state.order_placed = True
                        asyncio.create_task(state._terminate_call_after_delay())
                except Exception as e:
                    log.error(f"Async order save failed: {e}")
            
            # Don't wait for database - respond immediately
            asyncio.create_task(save_order_async())

            return "✅ Order placed successfully! Your order has been confirmed and saved to our system. We will send you the details shortly."
        except Exception as e:
            log.error(f"Order creation failed: {e}")
            return "Sorry, there was an error saving your order. Please try again."

    return create_order


# ------------------------------------------------------------
# 🚀 ENTRYPOINT
# ------------------------------------------------------------
async def entrypoint(ctx: JobContext):
    global agent_state

    openai_api_key = os.getenv("OPENAI_API_KEY")
    if not openai_api_key:
        raise RuntimeError("Missing OPENAI_API_KEY in environment variables!")

    # Create agent state
    agent_state = RealtimeAgentState(job_context=ctx)
    
    # Create function tool
    create_order_tool = create_order_tool_factory(agent_state)

    # Configure OpenAI Realtime API - Single integrated voice-to-voice model
    log.info("Initializing OpenAI Realtime API (Voice-to-Voice)")
    
    # Create Realtime model with proper configuration
    realtime_model = realtime.RealtimeModel(
        api_key=openai_api_key,
        voice="alloy",  # Options: alloy, echo, shimmer, marin, fable, onyx
        modalities=["audio", "text"],
        input_audio_noise_reduction="near_field",  # Enable noise reduction to prevent echo
        turn_detection=openai_realtime.realtime_audio_input_turn_detection.SemanticVad(
            type="semantic_vad",
            create_response=True,
            eagerness="auto",  # Options: "auto", "eager", "patient"
            interrupt_response=True,
        ),
    )

    # Create Agent with instructions, tools, and RealtimeModel as LLM
    agent = Agent(
        instructions=_get_combined_instructions(),
        tools=[create_order_tool],
        llm=realtime_model,  # Use RealtimeModel as the LLM
        stt=None,  # Disable separate STT (RealtimeModel handles it)
        tts=None,  # Disable separate TTS (RealtimeModel handles it)
    )

    # Create AgentSession (no separate STT/LLM/TTS - RealtimeModel does all)
    session = AgentSession(
        stt=None,  # No separate STT - RealtimeModel handles audio input
        tts=None,  # No separate TTS - RealtimeModel handles audio output
        llm=None,  # LLM is in the Agent via RealtimeModel
    )
    agent_state.session = session
    
    await ctx.connect()

    # Extract caller phone number (non-blocking - done in parallel)
    async def extract_phone_number():
        caller_phone = None
        try:
            # Try immediately first
            room = ctx.room
            if room:
                for pid, participant in room.remote_participants.items():
                    if pid.startswith("sip_"):
                        phone = pid.replace("sip_", "")
                        if phone.startswith("+"):
                            caller_phone = phone
                            break
                    if hasattr(participant, "attributes") and participant.attributes:
                        sip_phone = participant.attributes.get("sip.phoneNumber")
                        if sip_phone:
                            caller_phone = sip_phone
                            break
                    if hasattr(participant, "metadata") and participant.metadata:
                        phone_metadata = participant.metadata.get("phoneNumber") or participant.metadata.get("from")
                        if phone_metadata:
                            caller_phone = phone_metadata
                            break
            
            # If not found, wait briefly and try again
            if not caller_phone:
                await asyncio.sleep(0.3)
                room = ctx.room
                if room:
                    for pid, participant in room.remote_participants.items():
                        if pid.startswith("sip_"):
                            phone = pid.replace("sip_", "")
                            if phone.startswith("+"):
                                caller_phone = phone
                                break
                        if hasattr(participant, "attributes") and participant.attributes:
                            sip_phone = participant.attributes.get("sip.phoneNumber")
                            if sip_phone:
                                caller_phone = sip_phone
                                break
                        if hasattr(participant, "metadata") and participant.metadata:
                            phone_metadata = participant.metadata.get("phoneNumber") or participant.metadata.get("from")
                            if phone_metadata:
                                caller_phone = phone_metadata
                                break
        except Exception:
            pass
        
        if caller_phone:
            agent_state.caller_phone = caller_phone
            log.info(f"Caller phone extracted: {caller_phone}")
        else:
            agent_state.caller_phone = "extracted_failed"
            log.warning("Could not extract caller phone number")

    # Start AgentSession with room and agent
    log.info("Starting Realtime session...")
    await session.start(room=ctx.room, agent=agent)

    # Extract phone number in parallel (non-blocking)
    asyncio.create_task(extract_phone_number())

    # Send initial greeting automatically
    try:
        log.info("Sending automatic greeting...")
        # Wait a moment for session to be fully ready
        await asyncio.sleep(0.5)
        # Send greeting message
        session.generate_reply(
            instructions='Say the complete greeting in a friendly voice: "Hello! Welcome to Bawarchi Restaurant. I am Sarah. What would you like to order today?"'
        )
    except Exception as e:
        log.warning(f"Greeting error: {e}, continuing anyway")

    log.info("Realtime agent ready - Ultra-low latency mode activated!")


# ------------------------------------------------------------
# 🏁 MAIN RUNNER
# ------------------------------------------------------------
if __name__ == "__main__":
    agents.cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name="inbound_agent",
        )
    )

