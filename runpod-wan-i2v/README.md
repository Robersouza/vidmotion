# VidMotion — RunPod Serverless Wan I2V Worker

Uncensored open-weights Image-to-Video worker (`Wan-AI/Wan2.2-TI2V-5B-Diffusers` by default) compatible with `RunPodVideoProvider` (`VIDEO_PROVIDER=runpod`) in VidMotion.

## Recommended RunPod Serverless Settings
- **Container Image**: `ghcr.io/robersouza/vidmotion-wan-i2v:latest`
- **GPU**: `24 GB` (RTX 4090 / L40) or `48 GB` (L40S / A6000)
- **Container Disk**: `40 GB` (or attach a Network Volume at `/runpod-volume` so HuggingFace weights stay cached across cold starts)
- **Active Workers**: `0` (scale to zero = $0 when idle)
- **Max Workers**: `2`
- **Idle Timeout**: `5s`
- **FlashBoot**: Enabled

## Coolify Environment Variables
Once the endpoint is created, set in Coolify (`vidmotion / production`):
- `VIDEO_PROVIDER=runpod`
- `RUNPOD_API_KEY=<your RunPod API key>`
- `RUNPOD_ENDPOINT_ID=<your RunPod Serverless Endpoint ID>`
