from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Boolean, false
from datetime import datetime, timezone
from sqlalchemy.orm import relationship, declarative_base
from sqlalchemy_json import mutable_json_type
from sqlalchemy import CheckConstraint
from sqlalchemy import JSON
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

Base = declarative_base()

# Passed to Column(default=...) WITHOUT parentheses, so SQLAlchemy calls it on every insert.
# Aware UTC, because the refresh_token columns are timestamptz (spec 003 plan section 2.3).
def time_now():
    return datetime.now(timezone.utc)

# One row per issued refresh token (spec 003 plan section 2.3, ADR 0004: owners are users rows).
# No relationship() to User: without passive_deletes, deleting a user through the ORM would set
# user_id to NULL first and break NOT NULL; ON DELETE CASCADE in PostgreSQL deletes the tokens.
class RefreshToken(Base):
    __tablename__ = 'refresh_token'
    id = Column(Integer, primary_key=True)
    token_hash = Column(String(64), unique=True, nullable=False)
    family_id = Column(String(36), index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=time_now)

class User(Base):
    __tablename__ = 'users'
    id = Column(Integer,primary_key=True,index=True)
    username = Column(String,unique=True,nullable=False)
    password = Column(String,nullable=False)
    is_admin = Column(Boolean, nullable=False, server_default=false())

class IWord(Base):
    __tablename__ = 'iwords'
    id = Column(Integer,primary_key=True,index=True)
    word = Column(String,unique=True,nullable=False)
    count = Column(Integer, default=0)
    lastDetectedAt = Column(DateTime,default=datetime.now)
    # NULL until someone detects the word: no default, a fake user would break the foreign key
    # (spec 005 AC-5.1). The column was already nullable in the database, so no migration.
    lastDetectedBy = Column(String, ForeignKey("users.username"), nullable=True)
    transcriptionType = Column(String,default="upload")

    user = relationship("User", backref="last_detection")

class WordDetectionLog(Base):
    __tablename__ = "word_detection_log"

    id = Column(Integer, primary_key=True, index=True)
    word = Column(String,ForeignKey("iwords.word"))
    detectedAt = Column(DateTime, default=datetime.now)
    detectedBy = Column(String,ForeignKey("users.username"))
    transcriptionType = Column(String,default="upload")

    wordD = relationship("IWord", backref="word_detections")
    user = relationship("User", backref="user_detections")

class RealTimeSession(Base):
    __tablename__ = "rt_session"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String, unique=True, nullable=False)
    username = Column(String,ForeignKey("users.username"))
    exp_date = Column(DateTime, default=datetime.now)
    transcription = Column(mutable_json_type(dbtype=JSON, nested=True))

    user = relationship("User", backref="user_session")

class BatchTranscription(Base):
    __tablename__ = "batch_transcription"

    id = Column(Integer, primary_key = True, index=True)
    batch_id = Column(String, unique=True, nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False)
    username = Column(String,ForeignKey("users.username"),nullable=False)
    ingestion_status = Column(String,nullable=False,default="pending")
    ingestion_attempts = Column(Integer,nullable=False,default=0)
    audio_duration_ms = Column(Integer, nullable=False)
    segments = Column(JSONB,nullable=False)

    __table_args__ = (
            CheckConstraint("ingestion_status IN ('pending', 'done', 'failed')", name="check_ingestion_status"),
        )

    user = relationship("User", backref="user_batch")

class TranscriptionEmbeddings(Base):
    __tablename__ = "trcpt_embedding"
    
    id = Column(Integer, primary_key = True, index=True)
    session_id = Column(String, ForeignKey("rt_session.session_id"), nullable=True)
    batch_id = Column(String, ForeignKey("batch_transcription.batch_id"), nullable=True)
    embedding = Column(Vector(384),nullable=False)
    start_time = Column(Integer,nullable=False)
    end_time = Column(Integer, nullable=False)
    text = Column(String, nullable=False)

    __table_args__ = (
            CheckConstraint('(session_id IS NULL) != (batch_id IS NULL)', name="check_one_source"),
        )

    session = relationship("RealTimeSession", backref="emb_rt")
    batch = relationship("BatchTranscription", backref="emb_batch")
