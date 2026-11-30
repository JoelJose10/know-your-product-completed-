"""
LangGraph Pipeline
Orchestrates the document processing workflow:
1. Extract text from files
2. Chunk content
3. Generate embeddings
4. Store in Qdrant
5. Generate product summary
"""
from typing import List, Dict, Any, TypedDict, Annotated
from langgraph.graph import StateGraph, END

from app.services.extraction import TextExtractor, TextChunker
from app.services.qdrant_client import upsert_vectors
from app.services.job_store import job_store, JobStatus
from app.services.summarizer import summarize_documents


class PipelineState(TypedDict):
    """State for the document processing pipeline"""
    job_id: str
    file_paths: List[str]
    extracted_documents: List[Dict[str, Any]]
    chunks: List[Dict[str, Any]]
    vectors_count: int
    summary: Dict[str, Any]
    error_message: str | None
    current_step: str


def extract_text_node(state: PipelineState) -> PipelineState:
    """Extract text from all uploaded files"""
    job_store.update_job(
        state["job_id"],
        status=JobStatus.PROCESSING,
        progress=20,
        message="Extracting text from documents..."
    )
    
    try:
        extractor = TextExtractor()
        documents = extractor.extract_multiple(state["file_paths"])
        
        # Check for extraction errors
        successful_docs = [d for d in documents if "error" not in d]
        if not successful_docs:
            raise Exception("Failed to extract text from any document")
        
        return {
            **state,
            "extracted_documents": documents,
            "current_step": "chunk"
        }
    except Exception as e:
        return {
            **state,
            "error_message": f"Text extraction failed: {str(e)}",
            "current_step": "handle_error"
        }


def chunk_content_node(state: PipelineState) -> PipelineState:
    """Split extracted text into chunks"""
    job_store.update_job(
        state["job_id"],
        progress=40,
        message="Chunking content..."
    )
    
    try:
        chunker = TextChunker(chunk_size=1000, chunk_overlap=200)
        chunks = chunker.chunk_documents(state["extracted_documents"])
        
        if not chunks:
            raise Exception("No content chunks generated")
        
        return {
            **state,
            "chunks": chunks,
            "current_step": "embed"
        }
    except Exception as e:
        return {
            **state,
            "error_message": f"Chunking failed: {str(e)}",
            "current_step": "handle_error"
        }


async def embed_and_store_node(state: PipelineState) -> PipelineState:
    """Generate embeddings and store in Qdrant"""
    job_store.update_job(
        state["job_id"],
        progress=60,
        message="Generating embeddings and storing vectors..."
    )
    
    try:
        vectors_count = await upsert_vectors(state["chunks"], state["job_id"])
        
        return {
            **state,
            "vectors_count": vectors_count,
            "current_step": "summarize"
        }
    except Exception as e:
        return {
            **state,
            "error_message": f"Embedding/storage failed: {str(e)}",
            "current_step": "handle_error"
        }


async def generate_summary_node(state: PipelineState) -> PipelineState:
    """Generate product summary using LLM"""
    job_store.update_job(
        state["job_id"],
        progress=80,
        message="Generating product summary..."
    )

    try:
        summary = await summarize_documents(state["extracted_documents"])

        return {
            **state,
            "summary": summary,
            "current_step": "complete"
        }
    except Exception as e:
        return {
            **state,
            "error_message": f"Summary generation failed: {str(e)}",
            "current_step": "handle_error"
        }


def complete_node(state: PipelineState) -> PipelineState:
    """Mark job as complete"""
    job_store.set_job_completed(
        state["job_id"],
        summary=state["summary"],
        chunks=state["chunks"]
    )
    return state


def handle_error_node(state: PipelineState) -> PipelineState:
    """Handle pipeline errors"""
    job_store.set_job_failed(state["job_id"], state.get("error_message", "Unknown error"))
    return state


def route_next_step(state: PipelineState) -> str:
    """Route to next step based on current state"""
    if state.get("error_message"):
        return "handle_error"
    return state.get("current_step", "handle_error")


# Build the pipeline graph
def create_pipeline() -> StateGraph:
    """Create the LangGraph pipeline"""
    workflow = StateGraph(PipelineState)
    
    # Add nodes
    workflow.add_node("extract", extract_text_node)
    workflow.add_node("chunk", chunk_content_node)
    workflow.add_node("embed", embed_and_store_node)
    workflow.add_node("summarize", generate_summary_node)
    workflow.add_node("complete", complete_node)
    workflow.add_node("handle_error", handle_error_node)
    
    # Set entry point
    workflow.set_entry_point("extract")
    
    # Add edges
    workflow.add_conditional_edges(
        "extract",
        route_next_step,
        {
            "chunk": "chunk",
            "handle_error": "handle_error"
        }
    )
    
    workflow.add_conditional_edges(
        "chunk",
        route_next_step,
        {
            "embed": "embed",
            "handle_error": "handle_error"
        }
    )
    
    workflow.add_conditional_edges(
        "embed",
        route_next_step,
        {
            "summarize": "summarize",
            "handle_error": "handle_error"
        }
    )
    
    workflow.add_conditional_edges(
        "summarize",
        route_next_step,
        {
            "complete": "complete",
            "handle_error": "handle_error"
        }
    )
    
    workflow.add_edge("complete", END)
    workflow.add_edge("handle_error", END)
    
    return workflow.compile()


# Create pipeline instance
pipeline = create_pipeline()


async def process_documents(job_id: str, file_paths: List[str]):
    """
    Main entry point for document processing.
    Called as a background task from the upload endpoint.
    """
    initial_state: PipelineState = {
        "job_id": job_id,
        "file_paths": file_paths,
        "extracted_documents": [],
        "chunks": [],
        "vectors_count": 0,
        "summary": {},
        "error_message": None,
        "current_step": "extract"
    }
    
    try:
        # Run the pipeline
        await pipeline.ainvoke(initial_state)
    except Exception as e:
        # Catch any unhandled errors
        job_store.set_job_failed(job_id, f"Pipeline error: {str(e)}")
