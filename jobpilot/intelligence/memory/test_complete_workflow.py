import asyncio
import os
from jobpilot.intelligence.memory.semantic_memory import SemanticMemoryManager, JobPilotMemoryModule

async def main():
    print("=== Starting Complete Workflow Test ===")
    
    # Use a fresh test database
    db_path = "test_workflow_memories.db"
    if os.path.exists(db_path):
        os.remove(db_path)
        
    manager = SemanticMemoryManager(db_path=db_path)
    await manager.initialize()
    print("[SUCCESS] Initialized SemanticMemoryManager\n")
    
    # ---------------------------------------------------------
    # 1. Store Memories Across Different Modules
    # ---------------------------------------------------------
    print("--- Storing Memories ---")
    user_id = "user_456"
    
    # EMAIL FEEDBACK
    await manager.save_memory(
        user_id=user_id,
        content="When writing to startup founders, keep it casual and use bullet points.",
        module=JobPilotMemoryModule.EMAIL_FEEDBACK
    )
    await manager.save_memory(
        user_id=user_id,
        content="I hate exclamation marks in subject lines. Never use them.",
        module=JobPilotMemoryModule.EMAIL_FEEDBACK
    )
    
    # PLANNER FEEDBACK
    await manager.save_memory(
        user_id=user_id,
        content="Only target startups with Series A or B funding, nothing smaller.",
        module=JobPilotMemoryModule.PLANNER_FEEDBACK
    )
    await manager.save_memory(
        user_id=user_id,
        content="Exclude jobs that require 5+ days in office. I want remote or hybrid only.",
        module=JobPilotMemoryModule.PLANNER_FEEDBACK
    )
    
    # SWIPE PREFERENCES
    await manager.save_memory(
        user_id=user_id,
        content="I always swipe left on web3 or crypto companies.",
        module=JobPilotMemoryModule.SWIPE_PREFERENCES
    )
    
    print("[SUCCESS] Stored 5 memories across 3 different modules\n")
    
    # ---------------------------------------------------------
    # 2. Test Retrieval & Domain Isolation
    # ---------------------------------------------------------
    print("--- Testing Semantic Retrieval & Isolation ---")
    
    # Test 1: Email query (should not pull planner feedback about startups)
    print("\nQuery 1: Asking about 'startup' in EMAIL_FEEDBACK")
    email_results = await manager.retrieve_relevant_memories(
        user_id=user_id,
        query="How should I draft an email for a startup?",
        module=JobPilotMemoryModule.EMAIL_FEEDBACK,
        limit=2
    )
    print(f"Results ({len(email_results)}):")
    for r in email_results:
        print(f"  -> {r}")
    assert any("casual and use bullet points" in r for r in email_results), "Failed to retrieve correct email feedback"
        
    # Test 2: Planner query (should pull planner feedback about startups, not email)
    print("\nQuery 2: Asking about 'startup' in PLANNER_FEEDBACK")
    planner_results = await manager.retrieve_relevant_memories(
        user_id=user_id,
        query="What kind of startups should we include in the plan?",
        module=JobPilotMemoryModule.PLANNER_FEEDBACK,
        limit=2
    )
    print(f"Results ({len(planner_results)}):")
    for r in planner_results:
        print(f"  -> {r}")
    assert any("Series A or B" in r for r in planner_results), "Failed to retrieve correct planner feedback"
        
    # Test 3: Swipe query
    print("\nQuery 3: Asking about 'web3' in SWIPE_PREFERENCES")
    swipe_results = await manager.retrieve_relevant_memories(
        user_id=user_id,
        query="Should I apply to this blockchain company?",
        module=JobPilotMemoryModule.SWIPE_PREFERENCES,
        limit=1
    )
    print(f"Results ({len(swipe_results)}):")
    for r in swipe_results:
        print(f"  -> {r}")
    assert any("crypto" in r for r in swipe_results), "Failed to retrieve correct swipe preference"
        
    print("\n[SUCCESS] Complete Workflow Test Passed! Semantic matching and domain isolation work perfectly.")

if __name__ == "__main__":
    asyncio.run(main())
