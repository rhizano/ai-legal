#!/usr/bin/env python
"""Re-index all existing regulations that don't have chunks yet."""

import logging
from sqlalchemy import create_engine, text as sql_text
from sqlalchemy.orm import Session
from app.config import get_settings
from app.models.regulation_document import RegulationDocument
from app.services.indexer import index_document, IndexSourceType
from app.services.object_storage import get_object_storage, FileSystemObjectStorage
from app.services.audit_log import Actor
from app.services.contract_parser import LocalDocumentParser
import io

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def extract_text_from_file(data: bytes, filename: str):
    """Extract text from regulation file."""
    filename_lower = filename.lower()
    
    if filename_lower.endswith('.txt'):
        try:
            return data.decode('utf-8', errors='replace')
        except Exception as e:
            logger.warning(f"Failed to decode .txt: {e}")
            return None
    elif filename_lower.endswith('.html'):
        try:
            return data.decode('utf-8', errors='replace')
        except Exception as e:
            logger.warning(f"Failed to decode .html: {e}")
            return None
    elif filename_lower.endswith('.pdf') or filename_lower.endswith('.docx'):
        try:
            from app.models.enums import ContractFormat
            fmt = ContractFormat.PDF if filename_lower.endswith('.pdf') else ContractFormat.DOCX
            parser = LocalDocumentParser()
            parse_result = parser.parse(data, fmt)
            
            if parse_result.ok and parse_result.document_tree:
                # Use full_text() method to get all text
                text = parse_result.document_tree.full_text()
                return text if text else None
            else:
                logger.warning(f"Parsing failed: {parse_result.error}")
                return None
        except Exception as e:
            logger.warning(f"Text extraction failed: {e}")
            return None
    
    return None

def main():
    settings = get_settings()
    engine = create_engine(settings.database.url)
    storage = FileSystemObjectStorage(settings.object_storage_dir) if settings.object_storage_dir else get_object_storage()
    
    with Session(engine) as db:
        # Get chunk count before
        result = db.execute(sql_text('SELECT COUNT(*) as count FROM chunks'))
        chunk_count_before = result.scalar()
        logger.info(f"Chunks before reindex: {chunk_count_before}")
        
        # Get all regulations
        regulations = db.query(RegulationDocument).all()
        logger.info(f"Found {len(regulations)} regulations to index")
        
        indexed_count = 0
        failed_count = 0
        total_chunks_added = 0
        
        for reg in regulations:
            try:
                logger.info(f"Indexing regulation: {reg.jenis_peraturan} No. {reg.nomor} Tahun {reg.tahun}")
                
                # Retrieve file from storage
                try:
                    file_bytes = storage.get(reg.file_ref)
                except Exception as e:
                    logger.error(f"  ✗ Failed to retrieve file {reg.file_ref}: {str(e)[:100]}")
                    failed_count += 1
                    continue
                
                # Extract text
                text = extract_text_from_file(file_bytes, reg.file_ref)
                
                if text and text.strip():
                    # Index the regulation
                    try:
                        index_result = index_document(
                            db,
                            text=text,
                            source_id=reg.id,
                            source_type=IndexSourceType.REGULATION_DOCUMENT,
                            actor=Actor(component="ReindexScript"),
                        )
                        
                        db.commit()
                        
                        if index_result.ok:
                            logger.info(f"  ✓ Indexed: {index_result.chunks_added} chunks")
                            indexed_count += 1
                            total_chunks_added += index_result.chunks_added
                        else:
                            error_msgs = [e.message for e in index_result.errors]
                            logger.warning(f"  ⚠ Indexing had errors: {error_msgs}")
                            # Still count as partially successful if some chunks were added
                            if index_result.chunks_added > 0:
                                indexed_count += 1
                                total_chunks_added += index_result.chunks_added
                            else:
                                failed_count += 1
                    except Exception as e:
                        logger.error(f"  ✗ Indexing failed: {type(e).__name__}: {str(e)[:100]}")
                        failed_count += 1
                        db.rollback()
                else:
                    logger.warning(f"  ✗ No text extracted")
                    failed_count += 1
                    
            except Exception as e:
                logger.error(f"  ✗ Failed to process regulation {reg.id}: {type(e).__name__}: {str(e)[:100]}")
                failed_count += 1
                try:
                    db.rollback()
                except:
                    pass
        
        logger.info(f"\n{'='*50}")
        logger.info(f"=== REINDEX SUMMARY ===")
        logger.info(f"{'='*50}")
        logger.info(f"Total regulations processed: {len(regulations)}")
        logger.info(f"Successfully indexed: {indexed_count}")
        logger.info(f"Failed: {failed_count}")
        logger.info(f"Total chunks added: {total_chunks_added}")
        
        # Verify chunks were created
        try:
            result = db.execute(sql_text("SELECT COUNT(*) as count FROM chunks"))
            chunk_count_after = result.scalar()
            logger.info(f"Chunks before: {chunk_count_before}")
            logger.info(f"Chunks after: {chunk_count_after}")
            logger.info(f"Chunks added: {chunk_count_after - chunk_count_before}")
        except Exception as e:
            logger.error(f"Failed to query chunk count: {e}")

if __name__ == "__main__":
    main()
