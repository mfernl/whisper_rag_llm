from fastapi import FastAPI, UploadFile, HTTPException, Depends, Body
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
import os
from pydub import AudioSegment
import random
import subprocess
import io
from io import StringIO
import torch
from datetime import datetime,timedelta, timezone
import whisper
import warnings
import psutil
import asyncio
from queue import Queue
from threading import Thread
from sqlalchemy.orm import Session
from app.database import get_db, SessionLocal, get_engine
from app.config import get_secret_key
from app.models import User, IWord, WordDetectionLog
from app.security import hash_password, verify_password
import csv
from contextlib import asynccontextmanager
import threading
from app.auth import (check_logout, check_refresh_token, create_access_token, create_refresh_token,
                      require_user, revoke_family)
warnings.simplefilter(action="ignore",category=FutureWarning)


LOAD_MODEL = "tiny"
RTSESSION_EXP = 3600
WHISPER_VERSION = "v20240930"
CONNECTED_CLIENTS = 0
QUERIES_RECEIVED = 0
FILE_TRANSCRIPTIONS = 0
TIME_SPENT_TRANSCRIPTING = timedelta()

DEVICE = "cpu"
WORKER_STOP_TIMEOUT_SECS = 10   # at shutdown, wait this long for a transcription in progress

IWORDS_CACHE = []
IWORDS_LOCK = threading.Lock()

server_start_time = datetime.now()

sesiones = {}

transcription_queue = Queue() #cola para manejar todas las peticiones

def load_whisper_model():
    """Loads Whisper. Called once, at startup (spec 003 AC-6.2); tests replace it with a fake."""
    return whisper.load_model(LOAD_MODEL, device=DEVICE, download_root="/user_home/.cache/whisper")


# Startup runs up to "yield", shutdown runs after it (spec 003 plan section 2.8).
# No accounts are created here: admins come from "python -m app.create_admin" (spec 003 Q6).
@asynccontextmanager
async def lifespan(app: FastAPI):
    get_engine()      # spec 002 AC-3.1: without POSTGRES_* the app refuses to start
    get_secret_key()  # spec 003 AC-2.1: without SECRET_KEY the app refuses to start
    with SessionLocal() as db:   # outside a request: closed when the "with" ends (AC-5.2)
        load_iwords(db)

    app.state.model = load_whisper_model()
    app.state.worker = Thread(target=transcription_worker, args=(app.state.model,), daemon=True)
    app.state.worker.start()
    try:
        yield
    finally:
        transcription_queue.put(None)   # the worker exits when it reads None
        app.state.worker.join(timeout=WORKER_STOP_TIMEOUT_SECS)
        print("Cierre de API completado.")


app = FastAPI(docs_url=None, redoc_url=None, lifespan=lifespan)

def load_iwords(db:Session):
    global IWORDS_CACHE
    new_words = [word.word for word in db.query(IWord).all()]
    print(f"new words: {new_words}")
    with IWORDS_LOCK: #evitamos que una transcripción lea la lista cuando alguien la está modificando con addIwords o deleteIwords
        IWORDS_CACHE = new_words

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) 
path_swagger = os.path.join(BASE_DIR, "swagger-ui")
if not os.path.exists(path_swagger):
    raise RuntimeError(f"No se encontró la carpeta {path_swagger}")

app.mount("/docs",StaticFiles(directory=path_swagger,html=True))

@app.get("/openapi.json")
def get_openapi():
    return app.openapi()

async def create_idRT(data: list):
    data_token = data.copy()
    l = len(sesiones)
    id = str(random.randint(1,1000000000000)) + "#" + data_token["user"]
    return id

#carpeta donde almacenar el audio RT
RT_DIR = "./temp_audio_RT"
os.makedirs(RT_DIR, exist_ok=True)

#carpeta donde almacenar audio temporalmente
TEMP_DIR = "./temp_audio"
os.makedirs(TEMP_DIR, exist_ok=True)

@app.get("/crearRTsession")
async def crear_RTsession(user: User = Depends(require_user)):

    id_RT = await create_idRT({"user": user.username})
    expiracion = datetime.now(timezone.utc) + timedelta(seconds=RTSESSION_EXP) #sumarle a la hora actual el timedelta deseado
    exp_iso = expiracion.isoformat()
    if id_RT not in sesiones:
        sesiones[id_RT] = {
            "username": user.username,   # the owner; checked by check_session_owner()
            "cierre_inactividad": exp_iso,
            "transcription": []
        }
        #print(sesiones)
        return {"session_id": id_RT}
    else:
        raise HTTPException(
            status_code=400, detail="Sesión duplicada"
        )
    

def check_session_owner(RTsession_id: str, user: User) -> None:
    """404 if the real-time session doesn't exist; 403 if it belongs to another user
    (spec 003 AC-3.5). Compares usernames, not tokens: the endpoint no longer sees the raw
    token, and a user who logs in again still owns their session."""
    if RTsession_id not in sesiones:
        raise HTTPException(
            status_code=404, detail="No se ha encontrado la sesión"
        )
    if sesiones[RTsession_id]["username"] != user.username:
        raise HTTPException(
            status_code=403, detail="No autorizado para operar en este canal"
        )


@app.get("/cerrarRTsession")
async def cerrar_RTsession(RTsession_id, user: User = Depends(require_user)):

    check_session_owner(RTsession_id, user)

    full_transcription = ""
    for segment in sesiones[RTsession_id]["transcription"]:
        for seg in segment:
            full_transcription = full_transcription + seg["text"] #lo que devuelve whisper cuando transcribe está divido en segmentos con texto , voy iterando por esos segmentos para conseguir toda lo transcrito
    del sesiones[RTsession_id]
    return{ "session_id": RTsession_id, "full_transcription": full_transcription}


@app.put("/broadcast")
async def transcript_chunk(RTsession_id, uploaded_file: UploadFile, iWordDetection: bool, user: User = Depends(require_user), db: Session = Depends(get_db)):

    check_session_owner(RTsession_id, user)

    if not uploaded_file.filename.lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail="Solo se permiten archivos .wav")

    exp_iso = sesiones[RTsession_id]["cierre_inactividad"]
    exp = datetime.fromisoformat(exp_iso)
    #primer caso, se recibe una transmisión antes de que se cierre por inactividad => reseteo de la hora hasta cierre
    if datetime.now(timezone.utc) < exp:
        expiracion = datetime.now(timezone.utc) + timedelta(RTSESSION_EXP) 
        exp_iso = expiracion.isoformat()    
        sesiones[RTsession_id]["cierre_inactividad"] = exp_iso
        print(f"nueva hora de cierre: {sesiones[RTsession_id]}")
    #segundo caso, se recibe una transmisión cuando la sesión ha estado inactiva por 1h => devolvemos mensaje de que ha cerrado y llamamos a cerrarRTsession
    if datetime.now(timezone.utc) > exp:
        cerrada = await cerrar_RTsession(RTsession_id, user)   # a direct call: pass user, Depends doesn't run
        return {"Detail": "Sesión cerrada por inactividad", "Session_contents": cerrada}
    #chunk pequeño en teoria
    chunk = await uploaded_file.read()
    wav_io = io.BytesIO(chunk)
    try:
        original_audio = AudioSegment.from_file(wav_io, format="wav")
        pcm_audio = original_audio.set_channels(1).set_frame_rate(16000).set_sample_width(2)

        # Convertir a BytesIO para mantenerlo en memoria
        wav_buffer = io.BytesIO()
        pcm_audio.export(wav_buffer, format="wav")
        wav_buffer.seek(0)

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error procesando el audio: {str(e)}")

    audio = await save_temp_audio(wav_buffer.getvalue(),RT_DIR)
    try:
        out = await generar_transcripcion(audio,RT_DIR)
        sesiones[RTsession_id]["transcription"].append(out)
        path_archivo = os.path.join(RT_DIR,audio)
    finally:
        os.remove(path_archivo)

    palabras_detectadas = []

    if(iWordDetection):
        with IWORDS_LOCK:
                palabras_cache = IWORDS_CACHE

        for segment in out:
            for palabra in palabras_cache:
                if palabra in segment["text"].lower():
                    if palabra not in palabras_detectadas:
                        palabras_detectadas.append(palabra)

                    palabra_db = db.query(IWord).filter_by(word=palabra).first()
                    if palabra_db:   # user: the request's user, loaded by require_user
                        # registrar log
                        log = WordDetectionLog(
                            word=palabra_db.word,
                            detectedAt=datetime.now(),
                            detectedBy=user.username,
                            transcriptionType="broadcast:" + RTsession_id
                        )
                        db.add(log)
                        palabra_db.lastDetectedAt = datetime.now()
                        palabra_db.lastDetectedBy = user.username
                        palabra_db.transcriptionType = "broadcast:" + RTsession_id

        db.commit()   # one commit for the whole loop; get_db closes the session
        return {"session": RTsession_id,"transcripcion": out, "aviso_terminos_detectados": palabras_detectadas}


    return {"session": RTsession_id,"transcripcion": out}


async def save_temp_audio(audio_bytes,DIR):
    nombre = str(random.randint(1,10000000000000000000))
    audio = nombre + "temp.wav"
    file_path = os.path.join(DIR, audio)
    with open(file_path,"wb") as w:
        w.write(audio_bytes)
    print(f"Audio guardado en {file_path}")
    return audio


@app.put("/upload")
async def upload_archivo(uploaded_file: UploadFile, iWordDetection: bool, user: User = Depends(require_user), db: Session = Depends(get_db)):

    if not uploaded_file.filename.lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail="Solo se permiten archivos .wav")

    startTranscription = datetime.now()

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    global FILE_TRANSCRIPTIONS
    FILE_TRANSCRIPTIONS += 1

    audioFile = await uploaded_file.read()
    wav_io = io.BytesIO(audioFile) #convertir a un buffer en memoria
    try:
        original_audio = AudioSegment.from_file(wav_io, format="wav")
        pcm_audio = original_audio.set_channels(1).set_frame_rate(16000).set_sample_width(2)

        # Convertir a BytesIO para mantenerlo en memoria
        wav_buffer = io.BytesIO()
        pcm_audio.export(wav_buffer, format="wav")
        wav_buffer.seek(0) #mueve el puntero al inicio para leer el archivo 

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error procesando el audio: {str(e)}")

    params = {
        "channels": pcm_audio.channels,
        "sample_width": pcm_audio.sample_width,
        "frame_rate": pcm_audio.frame_rate,
        "frame_count": len(pcm_audio.get_array_of_samples())
    }

    nombre = await save_temp_audio(wav_buffer.getvalue(),TEMP_DIR)
    try:
        out = await generar_transcripcion(nombre,TEMP_DIR) #Temp dir, archivos se eliminan despues de transcribir
        path_archivo = os.path.join(TEMP_DIR,nombre)
    finally:
        os.remove(path_archivo)

    endTranscription = datetime.now()
    spentTranscripting = endTranscription - startTranscription
    palabras_detectadas = []

    global TIME_SPENT_TRANSCRIPTING
    TIME_SPENT_TRANSCRIPTING = TIME_SPENT_TRANSCRIPTING + spentTranscripting

    if(iWordDetection):
        with IWORDS_LOCK:
                palabras_cache = IWORDS_CACHE

        for segment in out:
            for palabra in palabras_cache:
                if palabra in segment["text"].lower():
                    if palabra not in palabras_detectadas:
                        palabras_detectadas.append(palabra)

                    palabra_db = db.query(IWord).filter_by(word=palabra).first()
                    if palabra_db:   # user: the request's user, loaded by require_user
                        # registrar log
                        log = WordDetectionLog(
                            word=palabra_db.word,
                            detectedAt=datetime.now(),
                            detectedBy=user.username
                        )
                        db.add(log)
                        palabra_db.lastDetectedAt = datetime.now()
                        palabra_db.lastDetectedBy = user.username

        db.commit()   # one commit for the whole loop; get_db closes the session
        return {"filename": uploaded_file.filename, "status": "success", "params": params, "duration": str(timedelta(seconds=int(spentTranscripting.total_seconds()))), "transcription": out, "aviso_terminos_detectados": palabras_detectadas}

    return {"filename": uploaded_file.filename, "status": "success", "params": params, "duration": str(timedelta(seconds=int(spentTranscripting.total_seconds()))), "transcription": out}


    
def transcription_worker(model):
    while True:
        task = transcription_queue.get()
        if task is None:
            break  # Salir si la cola cierra
        path_archivo, response_queue = task  # Extraer datos

        #with torch.cuda.stream(stream): Asegurar flujo CUDA separado
        result = model.transcribe(path_archivo,verbose=False,language="es")
        #print(result)
        content_w_timestamps = []
        for segment in result["segments"]:
            #print(f"\n {segment}")
            if es_segmento_valido(segment):
                
                content_w_timestamps.append({
                    "start": f"{segment['start']:.2f}",
                    "end": f"{segment['end']:.2f}",
                    "text": segment['text'].strip()
                })
            else:
                content_w_timestamps.append({
                    "start": f"{segment['start']:.2f}",
                    "end": f"{segment['end']:.2f}",
                    "text": '...'
                })
                    
        response_queue.put(content_w_timestamps)  # Enviar resultado de vuelta
        transcription_queue.task_done()

def es_segmento_valido(segment):
    return (
        segment["no_speech_prob"] < 0.6 and
        segment["avg_logprob"] > -1.0 and
        0.4 <= segment["compression_ratio"] <= 2.4
    )


async def generar_transcripcion(nombre,input_dir):

    path_archivo = os.path.join(input_dir,nombre)
    response_queue = Queue()
    transcription_queue.put((path_archivo, response_queue))

    # Esperar el resultado sin bloquear FastAPI
    result = await asyncio.to_thread(response_queue.get)
    return result
    
    


""" async def generar_transcripcion_RT(nombre,input_dir):

    #with torch.cuda.stream(torch.cuda.Stream()):  Flujo separado
    print(f"usando model: {LOAD_MODEL}")
    path_archivo = os.path.join(input_dir,nombre)
    result = MODEL_TURBO.transcribe(path_archivo,verbose=False,language="es")
    content_w_timestamps = []
    for segment in result["segments"]:
        if es_segmento_valido(segment):     
            #print(f"\n ################################################## \n {segment} \n ################################################## \n") 
            content_w_timestamps.append({
                "start": f"{segment['start']:.2f}",
                "end": f"{segment['end']:.2f}",
                "text": segment['text'].strip()
            })
        else:
            content_w_timestamps.append({
                "start": f"{segment['start']:.2f}",
                "end": f"{segment['end']:.2f}",
                "text": "..."
            })
    return content_w_timestamps """
    

@app.post("/register")
async def register(adminuname: str,adminpswd: str,name: str, password: str, db: Session = Depends(get_db)):

    await comprueboadmin(adminuname,adminpswd,db)

    existing = db.query(User).filter_by(username = name).first()

    if existing:
        raise HTTPException(
            status_code=400,
            detail="Already existing user"
        )

    hashed = hash_password(password)

    new_user = User(username = name, password = hashed)
    db.add(new_user)
    db.commit()

    return {"message": "Usuario creado", "id": new_user.id}


# A valid bcrypt hash that matches no real password, built once at import. /login checks the
# password against it when the username doesn't exist, so both failures cost one bcrypt
# check and take about as long (spec 003 AC-1.9, plan section 2.4).
DUMMY_HASH = hash_password("no user has this password")

@app.post("/login")
async def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """Reads username and password from a form body (spec 003 AC-3.3), the OAuth2 password
    flow that Swagger's "Authorize" button uses. Unknown user and wrong password get the
    same 401 (AC-1.9)."""
    global QUERIES_RECEIVED, CONNECTED_CLIENTS
    QUERIES_RECEIVED += 1

    user = db.query(User).filter_by(username=form_data.username).first()

    # verify_password always runs, against the dummy hash if there is no such user.
    password_ok = verify_password(form_data.password, user.password if user else DUMMY_HASH)
    if user is None or not password_ok:
        raise HTTPException(
            status_code=401,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    string_rtoken, refresh_token = create_refresh_token(user.id)   # new family, 24 h (AC-1.1)
    db.add(refresh_token)
    db.commit()

    CONNECTED_CLIENTS += 1
    return {
        "access_token": create_access_token(user.username),
        "token_type": "bearer",
        "refresh_token": string_rtoken,
    }

@app.post("/refresh")
def refresh(refresh_token: str = Body(..., embed=True), db: Session = Depends(get_db)):
    """Swaps a valid refresh token for a new access token and a new refresh token
    (rotation, spec 003 AC-1.7). The token comes in a JSON body {"refresh_token": "..."}
    (embed=True), not in the Authorization header: the client calls this when its access
    token has expired, so no access token is needed. A plain def, because its queries
    block (FastAPI runs it in a thread)."""
    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    token = check_refresh_token(refresh_token, db)

    # Revoke the old row and insert the new one in one commit: both happen or neither.
    # token was loaded by the query, so it is already in the session (no db.add needed).
    token.revoked_at = datetime.now(timezone.utc)
    string_rtoken, new_rtoken = create_refresh_token(token.user_id, token.family_id, token.expires_at)
    db.add(new_rtoken)
    db.commit()

    user = db.get(User, token.user_id)
    return {
        "access_token": create_access_token(user.username),
        "token_type": "bearer",
        "refresh_token": string_rtoken,
    }

@app.post("/logout")
def logout(user: User = Depends(require_user), refresh_token: str = Body(..., embed=True),
           db: Session = Depends(get_db)):
    """Ends the user's login (spec 003 AC-1.5): revokes every refresh token of its family,
    so the revocation lives in the database and survives a restart. This also covers a
    thief who rotated the token first: the token the thief got is in the same family
    (AC-1.10). Needs the access token too (require_user), and only the owner's refresh
    token is accepted. The access token is not revoked; it runs out within 30 minutes.
    A plain def, because its queries block."""
    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    token = check_logout(refresh_token, db, user)
    revoke_family(db, token.family_id)
    return {"message": "logout completed"}

@app.get("/appstatus")
async def requestAppStatus(user: User = Depends(require_user)):

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    current_time = datetime.now()
    uptime = current_time - server_start_time
    print(uptime)
    uptime_str = str(timedelta(seconds=int(uptime.total_seconds())))

    return {
        "uptime": uptime_str,
        "whisper_version": WHISPER_VERSION,
        "connected_clients": CONNECTED_CLIENTS
    }

@app.get("/hoststatus")
async def requestHostStatus(user: User = Depends(require_user)):

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    cpu = psutil.cpu_percent()
    ram = psutil.virtual_memory().percent
    total_mem = torch.cuda.get_device_properties(0).total_memory  # Total de la GPU
    reserved_mem = torch.cuda.memory_reserved(0)  # Memoria reservada por PyTorch
    allocated_mem = torch.cuda.memory_allocated(0)  # Memoria en uso por PyTorch
    free_mem = reserved_mem - allocated_mem  # Memoria realmente libre

    result = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],capture_output=True,text=True)
    temperatura = f"{result.stdout.strip()}°C"



    return {"Porcentage de uso de la cpu": cpu,
    "Porcentage de uso de la ram": ram,
    "Memoria Total (GB)": round(total_mem / 1e9,2),
    "Memoria Reservada (GB)": round(reserved_mem / 1e9,2),
    "Memoria Usada por PyTorch (GB)": round(allocated_mem / 1e9,2),
    "Memoria Libre (GB)": round(free_mem / 1e9,2),
    "Temperatura de la GPU": temperatura}

@app.get("/appstatistics")
async def requestAppStatistics(user: User = Depends(require_user)):

    global QUERIES_RECEIVED
    QUERIES_RECEIVED += 1

    return {
        "Total queries recibidas": QUERIES_RECEIVED,
        "Total transcripcion de archivos completos": FILE_TRANSCRIPTIONS,
        "Tiempo total transcribiendo": str(timedelta(seconds=int(TIME_SPENT_TRANSCRIPTING.total_seconds())))
    }

async def comprueboadmin(adminUname: str, adminpswd: str, db: Session):
    # db is the caller's request session (Depends(get_db)), which closes it (spec 003 AC-5.1).
    # Removed in T13, when require_admin replaces these query-parameter credentials.
    existing = db.query(User).filter_by(username = adminUname, is_admin = True).first()

    if not existing:
        raise HTTPException(
            status_code=404,
            detail="Admin not found"
        )

    pw = existing.password

    if not verify_password(adminpswd,pw):
        raise HTTPException(
            status_code=401,
            detail="Password error"
        )

@app.post("/addIWordsCsv")
async def addIWords(uploaded_file: UploadFile, adminUname: str, adminpswd: str, db: Session = Depends(get_db)):

    await comprueboadmin(adminUname,adminpswd,db)

    if not uploaded_file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="csv file required")
    
    iwords = await uploaded_file.read()
    iwordsDecoded = iwords.decode("utf-8")  #Pasamos a String
    csv_reader = csv.reader(StringIO(iwordsDecoded),delimiter=',')

    added = []

    for row in csv_reader:
        for word in row:
            iword = word.strip().lower()
            existing = db.query(IWord).filter_by(word = iword).first()
            if not existing:
                new_iword = IWord(word = iword)
                db.add(new_iword)
                added.append(iword)
    db.commit()

    load_iwords(db)

    if added == []:
        return {"add": "csv_file", "status": "failed", "detail": "all words already in database"}
    else:
        return{"add": "csv_file", "status": "success","added words": added}

@app.post("/deleteIWordsCsv")
async def deleteIWords(deleteAll: int,uploaded_file: UploadFile, adminUname: str, adminpswd: str, db: Session = Depends(get_db)):

    await comprueboadmin(adminUname,adminpswd,db)

    if deleteAll == 1:

        db.query(IWord).delete()
        db.commit()
        load_iwords(db)

        is_empty = db.query(IWord).count() == 0
        if not is_empty:
            return{"delete": "all", "status": "failed", "detail": "Error trying to delete table IWord contents"}
        else:
            return{"delete": "all","status":"success"}
        
    elif deleteAll == 0:
        if not uploaded_file.filename.lower().endswith(".csv"):
            raise HTTPException(status_code=400, detail="csv file required")
    
        iwords = await uploaded_file.read()
        iwordsDecoded = iwords.decode("utf-8")  #Pasamos a String
        csv_reader = csv.reader(StringIO(iwordsDecoded),delimiter=',')

        deleted = []

        for row in csv_reader:
            for word in row:
                iword = word.strip().lower()
                existing = db.query(IWord).filter_by(word = iword).first()
                if existing:
                    db.delete(existing)
                    deleted.append(iword)
        db.commit()

        load_iwords(db)
        if deleted == []:
            return {"delete": "csv_file", "status": "failed", "detail": "all words already deleted or not added yet."}
        else:
            return{"delete": "csv_file", "status": "success","deleted words": deleted}









    

    
    

        