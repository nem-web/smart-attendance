# ML Service - Smart Attendance System

Machine Learning microservice for face recognition operations in the Smart Attendance System.

## Features

- **Face Encoding**: Extract 128-dimensional face embeddings from images
- **Face Detection**: Detect multiple faces in classroom photos
- **Face Matching**: Match detected faces against student database
- **Liveness Detection**: Anti-spoofing using MediaPipe Face Mesh (Structural Integrity)
- **Batch Operations**: Process multiple faces efficiently
- **Stateless Design**: No database dependencies, pure ML operations

- **Scalable**: Can be deployed independently and scaled horizontally

## Tech Stack

- **Framework**: FastAPI
- **ML Library**: face_recognition (dlib-based)
- **Image Processing**: OpenCV, Pillow
- **Numerical Computing**: NumPy

## API Endpoints

### POST /api/ml/encode-face
Encode a single face from an image.

**Request:**
```json
{
  "image_base64": "base64_encoded_image",
  "validate_single": true,
  "min_face_area_ratio": 0.05,
  "num_jitters": 5
}
```

**Response:**
```json
{
  "success": true,
  "embedding": [128 floats],
  "face_location": {"top": 100, "right": 300, "bottom": 400, "left": 150},
  "metadata": {
    "face_area_ratio": 0.15,
    "image_dimensions": [640, 480]
  }
}
```

### POST /api/ml/detect-faces
Detect multiple faces in an image.

**Request:**
```json
{
  "image_base64": "base64_encoded_image",
  "min_face_area_ratio": 0.04,
  "num_jitters": 3,
  "model": "hog"
}
```

**Response:**
```json
{
  "success": true,
  "faces": [
    {
      "embedding": [128 floats],
      "location": {"top": 100, "right": 300, "bottom": 400, "left": 150},
      "face_area_ratio": 0.15,
      "is_live": true 
    }
  ],
  "count": 1,
  "metadata": {
    "image_dimensions": [1920, 1080],
    "processing_time_ms": 245
  }
}
```

## Anti-Spoofing Strategy

We employ a passive liveness detection mechanism to prevent presentation attacks (e.g., holding up a photo or screen).

**Current Implementation:**
1.  **Face Mesh Analysis**: Uses MediaPipe Face Mesh to attempt constructing a 3D structural model of the detected face.
2.  **Blur Check**: Calculates Laplacian Variance to detect lack of high-frequency details (common in re-captured photos).
3.  **Color Diversity**: Checks Standard Deviation of color channels to reject images with compressed dynamic range (screens).

**Configuration:**
- Enable/Disable via `ML_LIVENESS_CHECK=true/false` (Default: `true`).
- `LIVENESS_BLUR_THRESHOLD`: Minimum Laplacian Variance score (Default: 100).
- `LIVENESS_COLOR_MIN_STD`: Minimum Color Standard Deviation (Default: 15.0).

### Future Enhancements
- Integration of blink detection (challenge-response) or texture analysis.


### POST /api/ml/batch-match
Match multiple faces against candidate embeddings.

**Request:**
```json
{
  "detected_faces": [
    {"embedding": [128 floats]}
  ],
  "candidate_embeddings": [
    {
      "student_id": "student_id_1",
      "embeddings": [[128 floats], [128 floats]]
    }
  ],
  "confident_threshold": 0.50,
  "uncertain_threshold": 0.60
}
```

**Response:**
```json
{
  "success": true,
  "matches": [
    {
      "face_index": 0,
      "student_id": "student_id_1",
      "distance": 0.42,
      "status": "present"
    }
  ]
}
```

### GET /health
Health check endpoint.

**Response:**
```json
{
  "status": "healthy",
  "service": "ML Service",
  "version": "1.0.0",
  "models_loaded": true,
  "uptime_seconds": 3600
}
```

## Local Development

### Prerequisites

- Python 3.10+
- CMake (for building dlib)
- Build tools (gcc, g++)

### Installation

```bash
# Clone the repository
cd server/ml-service

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Download required MediaPipe models
python3 download_models.py

# Copy environment file
cp .env.example .env

# Generate a unique local development API key
printf 'ML_API_KEY=%s\n' "$(openssl rand -hex 32)" > .env

# Run the service
python -m app.main
```

The service will be available at `http://localhost:8001`

### MediaPipe Model Setup

The service requires the MediaPipe BlazeFace Short Range model for face detection.

**Automatic Download (Recommended):**
```bash
python3 download_models.py
```

**Manual Download:**
If automatic download fails (network restrictions), see [MODEL_README.md](MODEL_README.md) for alternative download methods.

**Docker Deployment:**
The model is automatically downloaded during container startup via the `entrypoint.sh` script.

### Testing

Export your configured `ML_API_KEY` into the shell environment before running the curl or Docker commands below.


```bash
# Test health endpoint
curl http://localhost:8001/health \
  -H "X-API-Key: $ML_API_KEY"

# Test face encoding (requires base64 image)
curl -X POST http://localhost:8001/api/ml/encode-face \
  -H "X-API-Key: $ML_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"image_base64": "YOUR_BASE64_IMAGE"}'
```

## Docker Deployment

### Prerequisites

The ML service requires the MediaPipe BlazeFace model, which is automatically downloaded during container startup.

### Build Image

```bash
docker build -t ml-service:latest .
```

The Dockerfile includes an entrypoint script that will download the model if it's not present.

### Run Container

```bash
docker run -p 8001:8001 \
  -e LOG_LEVEL=info \
  -e ML_API_KEY \
  ml-service:latest
```

On first run, you'll see:
```
Starting ML Service initialization...
Model file not found. Attempting to download...
Downloading MediaPipe BlazeFace model from...
✓ Successfully downloaded blaze_face_short_range.tflite
Starting uvicorn server...
```

### Docker Compose

```bash
# From server directory
docker-compose up ml-service
```

## Environment Variables

See `.env.example` for all configuration options.

Key variables:
- `HOST`: Server host (default: 0.0.0.0)
- `PORT`: Server port (default: 8001)
- `ML_MODEL`: Face detection model - "hog" (CPU) or "cnn" (GPU)
- `NUM_JITTERS`: Number of re-samplings for encoding (default: 5)
- `LOG_LEVEL`: Logging level (info, debug, warning, error)

## Performance Considerations

### Face Detection Models

- **HOG (Histogram of Oriented Gradients)**: CPU-friendly, faster, good for production
- **CNN (Convolutional Neural Network)**: GPU-required, slower, more accurate

### Optimization Tips

1. Use `num_jitters=1` for faster encoding (less accurate)
2. Use HOG model for CPU-based deployments
3. Scale horizontally for high load (multiple instances)
4. Consider GPU instances for CNN model
5. Implement result caching in frontend/backend

### Resource Requirements

- **CPU**: 1-2 cores recommended
- **Memory**: 1-2 GB RAM
- **Processing Time**: 
  - Single face encoding: ~500ms (CPU)
  - Detect 10 faces: ~1-2s (CPU)
  - Batch matching: ~50ms per student

## Scaling

### Horizontal Scaling

Deploy multiple instances behind a load balancer:

```yaml
# docker-compose.yml
ml-service:
  deploy:
    replicas: 3
```

### Kubernetes

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: ml-service
spec:
  replicas: 3
  selector:
    matchLabels:
      app: ml-service
  template:
    metadata:
      labels:
        app: ml-service
    spec:
      containers:
      - name: ml-service
        image: ml-service:latest
        ports:
        - containerPort: 8001
        resources:
          requests:
            memory: "1Gi"
            cpu: "1000m"
          limits:
            memory: "2Gi"
            cpu: "2000m"
```

## Serverless Deployment

### AWS Lambda (with Container Support)

```dockerfile
# Dockerfile.lambda
FROM public.ecr.aws/lambda/python:3.10

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app/ ${LAMBDA_TASK_ROOT}/app/

CMD ["app.lambda_handler.handler"]
```

### Google Cloud Run

```bash
# Build and deploy
gcloud builds submit --tag gcr.io/PROJECT_ID/ml-service
gcloud run deploy ml-service --image gcr.io/PROJECT_ID/ml-service --memory 2Gi
```

## Monitoring

### Health Checks

- Endpoint: `GET /health`
- Frequency: Every 30 seconds
- Timeout: 10 seconds

### Metrics to Monitor

- Request latency (p50, p95, p99)
- Error rate
- Memory usage
- CPU usage
- Request throughput

### Logging

Logs are output to stdout in JSON format:

```json
{
  "timestamp": "2024-01-20T10:30:00Z",
  "level": "INFO",
  "message": "Face detection completed",
  "duration_ms": 245,
  "faces_detected": 5
}
```

## Troubleshooting

### Common Issues

**1. "Unable to open file at /app/app/ml/blaze_face_short_range.tflite"**
- **Cause**: MediaPipe model file is missing
- **Solution**: 
  - Local: Run `python3 download_models.py`
  - Docker: Ensure the entrypoint script runs (check Docker logs)
  - Manual: Download from MediaPipe and place in `app/ml/` directory
- **See**: [MODEL_README.md](MODEL_README.md) for detailed instructions

**2. "No face detected" errors**
- Ensure image contains a clear, frontal face
- Check image quality and lighting
- Adjust `min_face_area_ratio` parameter

**3. Slow performance**
- Use HOG model instead of CNN
- Reduce `num_jitters` parameter
- Scale horizontally

**4. High memory usage**
- Limit concurrent requests
- Use connection pooling
- Monitor for memory leaks

**5. Build failures**
- Ensure CMake and build tools are installed
- Check dlib installation logs
- Try using pre-built wheel packages

**6. Model download failures in Docker**
- Check network connectivity from container
- Verify no firewall blocking Google Cloud Storage
- If persistent, manually download model and rebuild image
- See [MODEL_README.md](MODEL_README.md) for manual download

## Readiness, Warm-Up, and Latency Targets

### Readiness Contract (`GET /health/ready`)

The ML service exposes a minimal, unauthenticated readiness endpoint for the frontend (`useMlReadiness`) and deployment checks:

- **HTTP `200`** when model initialization and synthetic warm-up have succeeded:
  ```json
  { "status": "ready", "ready": true, "phase": "ready", "timestamp": "..." }
  ```
- **HTTP `503`** while initializing, warming up, or after a startup failure:
  ```json
  { "status": "not_ready", "ready": false, "phase": "starting | warming_up | failed", "timestamp": "..." }
  ```
- No file paths, model filenames, secrets, stack traces, or exception messages are returned publicly. Startup failures emit structured internal logs (`ml_warmup_started`, `ml_warmup_succeeded`, `ml_warmup_failed` with `error_type` only).
- Protected ML endpoints (`/`, `/api/ml/*`) continue enforcing `X-API-Key`.

### Startup Warm-Up & Resource Controls

- On startup (`lifespan`), a background task loads the singleton MediaPipe BlazeFace detector (guarded by a `threading.Lock` so concurrent requests never allocate duplicate models on Render's starter plan) and runs one synthetic `160x160` zeroed RGB inference (no user data).
- Warm-up time is bounded by `ML_WARMUP_TIMEOUT_SECONDS` (default: `30`). On timeout or error, readiness transitions to `failed` (`503`) rather than claiming false readiness.
- On the frontend, `MarkAttendance` and `Dashboard` poll `/health/ready` with bounded exponential backoff (`2s` initial, `1.5x` factor, `30s` max, `8` retries, `5s` request timeout) and display `connecting`, `warming-up`, `retrying`, `unavailable` (with manual Retry), and `ready` states.

### Agreed Latency Targets

| Metric | Target | Notes |
| --- | --- | --- |
| Warm `GET /health/ready` | `< 100 ms` (p95) | Non-blocking JSON snapshot |
| Model load + synthetic warm-up (warm container) | `< 10 s` | Bounded by `ML_WARMUP_TIMEOUT_SECONDS` |
| First `/api/ml/detect-faces` after ready | `< 500 ms` | Graph/buffers already allocated during warm-up |
| Full cold container wake-up (Render starter) | Host-dependent | Surface `warming-up` / `retrying` in UI instead of false ready |

### Staging Cold/Warm Smoke Test (No Production Data)

1. Start the service (or wake staging) and poll readiness:
   ```bash
   curl -i -w "\ntime_total=%{time_total}s\n" "${ML_SERVICE_URL}/health/ready"
   ```
   Verify `503` while `phase` is `starting`/`warming_up`, then `200` with `"ready": true`.
2. Measure warm readiness latency:
   ```bash
   for i in 1 2 3; do
     curl -s -o /dev/null -w "ready_${i}=%{time_total}s code=%{http_code}\n" "${ML_SERVICE_URL}/health/ready"
   done
   ```
3. Send one synthetic blank image (requires `X-API-Key`; no student images):
   ```bash
   SYNTH_B64=$(python3 -c 'import base64,io; from PIL import Image; b=io.BytesIO(); Image.new("RGB",(160,160),(128,128,128)).save(b,"JPEG"); print(base64.b64encode(b.getvalue()).decode())')
   curl -s -w "\ndetect_first=%{time_total}s code=%{http_code}\n" \
     -H "Content-Type: application/json" \
     -H "X-API-Key: ${ML_API_KEY}" \
     -d "{\"image_base64\":\"${SYNTH_B64}\"}" \
     "${ML_SERVICE_URL}/api/ml/detect-faces"
   ```
4. Repeat step 3 once more to compare first-after-ready vs steady-state latency and verify the server logs contain `ml_warmup_succeeded` with `load_ms`, `warmup_ms`, and `total_ms`.

## API Documentation

Interactive API docs available at:
- Swagger UI: `http://localhost:8001/docs`
- ReDoc: `http://localhost:8001/redoc`

## Security

- All ML API requests require a valid `X-API-Key` header.
- Configure `ML_API_KEY` explicitly before starting the service.
- The legacy `API_KEY` variable remains supported.
- Missing, blank, or insecure fallback keys prevent startup.
- Use the same secret in the backend and ML service environments.
- Provision production secrets through the Render dashboard.
- Never commit API keys or `.env` files to source control.
- Restrict ML service access using private networks and firewall rules.

## Contributing

See main repository CONTRIBUTING.md

## License

See main repository LICENSE
