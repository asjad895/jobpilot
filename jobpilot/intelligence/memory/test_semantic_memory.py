import asyncio
from jobpilot.intelligence.memory.semantic_memory import SemanticMemoryManager, JobPilotMemoryModule

async def main():
    print("Initializing SemanticMemoryManager...")
    manager = SemanticMemoryManager(db_path="test_jobpilot_memories.db")
    
    # Store some mock email feedback
    print("Saving mock memory 1...")
    await manager.save_memory(
        user_id="user_123",
        content="I prefer shorter, punchy subject lines under 5 words.",
        module=JobPilotMemoryModule.EMAIL_FEEDBACK
    )
    
    print("Saving mock memory 2...")
    await manager.save_memory(
        user_id="user_123",
        content="Always include a call to action asking for a brief 10 minute sync.",
        module=JobPilotMemoryModule.EMAIL_FEEDBACK
    )
    
    # Retrieve memories based on a query
    print("Retrieving memories related to 'subject lines'...")
    results = await manager.retrieve_relevant_memories(
        user_id="user_123",
        query="What should the subject line be?",
        module=JobPilotMemoryModule.EMAIL_FEEDBACK,
        limit=1
    )
    
    print("\nResults:")
    for i, res in enumerate(results):
        print(f"{i+1}. {res}")

if __name__ == "__main__":
    asyncio.run(main())
