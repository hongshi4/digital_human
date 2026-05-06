import Hls from 'hls.js'

let duix = null
let DuixCtor = null
let sessionStarted = false
let conversationId = null
let currentMode = 'local'
let currentSessionId = null
let currentPlayerType = 'hls'
let currentControlUrl = ''
let hls = null
let rtcPeer = null
let localAudioPlayer = null
let isSending = false
const containerSelector = '#digital-human-container'
const BACKEND_BASE_URL = 'http://127.0.0.1:8000'
const AUDIO_OUTPUT_MODE = 'device'

const CONFIG = {
    platform: 'duix.com',
    streamUrl: ''
}

async function fetchJson(url, options) {
    const response = await fetch(url, options)
    if (!response.ok) {
        const text = await response.text()
        throw new Error(text || `request failed: ${response.status}`)
    }
    return response.json()
}

async function getAvatarConfig() {
    return fetchJson(`${BACKEND_BASE_URL}/avatar/config`)
}

async function getToken() {
    return fetchJson(`${BACKEND_BASE_URL}/token`)
}

function ensureLocalVideoElement() {
    const container = document.getElementById('digital-human-container')
    let video = document.getElementById('local-avatar-video')
    if (!video) {
        video = document.createElement('video')
        video.id = 'local-avatar-video'
        video.autoplay = true
        video.muted = true
        video.defaultMuted = true
        video.setAttribute('muted', '')
        video.volume = 1
        video.playsInline = true
        video.controls = false
        video.addEventListener('error', () => {
            addMessage('Error: 本地流播放失败，请检查OBS是否已开始直播以及SRS是否在运行。', 'bot')
        })
        container.appendChild(video)
    }
    return video
}

function bindClickToResume(video) {
    const resume = async () => {
        try {
            await video.play()
            document.removeEventListener('click', resume)
        } catch (_) {}
    }
    document.addEventListener('click', resume, { once: false })
}

async function initLocalStream(streamUrl) {
    const video = ensureLocalVideoElement()
    if (!streamUrl) {
        throw new Error('stream url is empty, set LOCAL_AVATAR_STREAM_URL in backend .env')
    }
    if (rtcPeer) {
        rtcPeer.close()
        rtcPeer = null
    }
    if (video.srcObject) {
        video.srcObject = null
    }
    if (hls) {
        hls.destroy()
        hls = null
    }
    const useWebRtc = currentPlayerType === 'webrtc' || streamUrl.startsWith('webrtc://')
    video.muted = true
    if (currentPlayerType === 'hls' && streamUrl.includes('.m3u8') && Hls.isSupported()) {
        startHlsPlayback(video, streamUrl)
        return
    }
    if (useWebRtc) {
        try {
            await playWebRtcStream(video, streamUrl)
        } catch (e) {
            const hlsFallback = toHlsUrl(streamUrl)
            addMessage(`Error: WebRTC播放失败，已自动回退HLS。(${e.message})`, 'bot')
            if (Hls.isSupported()) {
                startHlsPlayback(video, hlsFallback)
            } else {
                video.src = hlsFallback
                video.play().catch(() => {})
            }
        }
        return
    }
    video.src = streamUrl
    video.play().catch(() => {})
}

function getWebRtcPlayApi(streamUrl) {
    const normalized = streamUrl.replace(/^webrtc:\/\//, 'http://')
    const parsed = new URL(normalized)
    return `http://${parsed.hostname}:1985/rtc/v1/play/`
}

function toHlsUrl(streamUrl) {
    const normalized = streamUrl.replace(/^webrtc:\/\//, 'http://')
    const parsed = new URL(normalized)
    const path = parsed.pathname.replace(/\/+$/, '')
    const appStream = path.startsWith('/') ? path.slice(1) : path
    const fileName = appStream.split('/').pop()
    return `${BACKEND_BASE_URL}/proxy/live/${fileName}.m3u8`
}

function startHlsPlayback(video, streamUrl) {
    hls = new Hls({
        lowLatencyMode: true,
        liveSyncDurationCount: 1,
        liveMaxLatencyDurationCount: 3,
        maxBufferLength: 5,
        backBufferLength: 10
    })
    hls.on(Hls.Events.ERROR, (_, data) => {
        if (data?.fatal) {
            addMessage('Error: HLS推流中断，请检查OBS推流和SRS状态。', 'bot')
        }
    })
    hls.loadSource(streamUrl)
    hls.attachMedia(video)
    video.play().catch(() => {})
}

async function playWebRtcStream(video, streamUrl) {
    const api = getWebRtcPlayApi(streamUrl)
    const pc = new RTCPeerConnection({ iceServers: [] })
    pc.addTransceiver('audio', { direction: 'recvonly' })
    pc.addTransceiver('video', { direction: 'recvonly' })
    let resolveTrack = null
    let rejectTrack = null
    const trackPromise = new Promise((resolve, reject) => {
        resolveTrack = resolve
        rejectTrack = reject
    })
    const trackTimeout = setTimeout(() => {
        rejectTrack(new Error('未收到WebRTC媒体轨道'))
    }, 6000)
    pc.ontrack = (event) => {
        clearTimeout(trackTimeout)
        video.srcObject = event.streams[0]
        video.play().catch(() => {
            addMessage('Error: 浏览器拦截了自动播放，请点击视频区域后重试。', 'bot')
            bindClickToResume(video)
        })
        resolveTrack()
    }
    const offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    const response = await fetch(api, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            api,
            streamurl: streamUrl,
            clientip: null,
            sdp: offer.sdp
        })
    })
    if (!response.ok) {
        throw new Error(`WebRTC play failed: ${response.status}`)
    }
    const payload = await response.json()
    const answerSdp = payload?.sdp || payload?.data?.sdp
    if (!answerSdp) {
        throw new Error(`WebRTC answer sdp missing: ${JSON.stringify(payload)}`)
    }
    await pc.setRemoteDescription({ type: 'answer', sdp: answerSdp })
    await trackPromise
    await waitForFirstFrame(video, 5000)
    rtcPeer = pc
}

async function waitForFirstFrame(video, timeoutMs) {
    const startedAt = Date.now()
    while (Date.now() - startedAt < timeoutMs) {
        if ((video.videoWidth || 0) > 0 && !video.paused) {
            return
        }
        await new Promise((resolve) => setTimeout(resolve, 120))
    }
    throw new Error('WebRTC已连接但未渲染视频帧')
}

async function initCloudDuix() {
    if (!DuixCtor) {
        const mod = await import('duix-guiji-light')
        DuixCtor = mod.default
    }
    const { sign, conversationId: serverConversationId, platform } = await getToken()
    conversationId = serverConversationId
    if (!conversationId) {
        throw new Error('missing conversationId from /token')
    }
    if (platform) {
        CONFIG.platform = platform
    }
    duix = new DuixCtor()
    const onInitSuccess = () => {
        document.getElementById('controls').classList.add('hidden')
        startCloudSession()
    }
    duix.on('initialSuccess', onInitSuccess)
    duix.on('initialSucccess', onInitSuccess)
    duix.on('intialSucccess', onInitSuccess)
    duix.on('error', (err) => addMessage('Error: ' + JSON.stringify(err), 'bot'))
    await duix.init({
        sign,
        containerLable: containerSelector,
        conversationId,
        platform: CONFIG.platform
    })
}

async function startCloudSession() {
    if (!duix) return
    await duix.start({
        conversationId,
        openAsr: false,
        muted: false,
        enableLLM: 0,
        useActSection: true
    })
    sessionStarted = true
}

async function startLocalSession() {
    const payload = await fetchJson(`${BACKEND_BASE_URL}/session/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: currentSessionId })
    })
    currentSessionId = payload.session_id
    currentPlayerType = payload.player_type || 'hls'
    CONFIG.streamUrl = payload.stream_url || ''
    await initLocalStream(CONFIG.streamUrl)
    sessionStarted = true
    document.getElementById('controls').classList.add('hidden')
}

window.startDigitalHuman = async () => {
    const btn = document.querySelector('#controls button')
    btn.innerText = 'Loading...'
    btn.disabled = true
    const video = ensureLocalVideoElement()
    video.muted = true
    video.defaultMuted = true
    video.setAttribute('muted', '')
    video.play().catch(() => {})
    try {
        const config = await getAvatarConfig()
        currentMode = config.mode || 'local'
        currentControlUrl = (config.control_url || '').trim()
        if (currentMode === 'local') {
            CONFIG.streamUrl = config.stream_url || ''
            currentPlayerType = config.player_type || 'hls'
            await startLocalSession()
            if (!currentControlUrl) {
                addMessage('当前未配置 Android 控制服务，将仅播放本地流和网页音频播报。', 'bot')
            }
        } else {
            if (!duix) {
                await initCloudDuix()
            } else {
                await startCloudSession()
            }
        }
    } catch (error) {
        addMessage('Error: ' + error.message, 'bot')
    } finally {
        if (!sessionStarted) {
            btn.innerText = 'Start Interaction'
            btn.disabled = false
        }
    }
}

window.sendMessage = async () => {
    if (isSending) {
        return
    }
    const input = document.getElementById('user-input')
    const sendBtn = document.querySelector('.input-row button')
    const text = input.value.trim()
    if (!text) return
    isSending = true
    input.disabled = true
    if (sendBtn) sendBtn.disabled = true
    addMessage(text, 'user')
    input.value = ''
    try {
        const data = await fetchJson(`${BACKEND_BASE_URL}/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message: text })
        })
        addMessage(`${data.reply}\n\n(模型耗时: ${data.latency_ms}ms)`, 'bot')
        if (currentMode === 'local') {
            if (!currentSessionId) {
                await startLocalSession()
            }
            const speakResult = await fetchJson(`${BACKEND_BASE_URL}/speak`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    session_id: currentSessionId,
                    text: data.reply,
                    interrupt: true
                })
            })
            if (speakResult.audio_url) {
                if (AUDIO_OUTPUT_MODE === 'web') {
                    await playLocalAudio(speakResult.audio_url)
                } else if (!currentControlUrl) {
                    await playLocalAudio(speakResult.audio_url)
                }
            }
            return
        }
        if (duix) {
            try {
                await duix.break()
            } catch (e) {}
            await duix.speak({
                content: data.reply,
                interrupt: true
            })
        }
    } catch (error) {
        addMessage('Error: ' + error.message, 'bot')
    } finally {
        isSending = false
        input.disabled = false
        if (sendBtn) sendBtn.disabled = false
    }
}

async function playLocalAudio(audioUrl) {
    if (!localAudioPlayer) {
        localAudioPlayer = new Audio()
        localAudioPlayer.autoplay = true
    }
    localAudioPlayer.pause()
    localAudioPlayer.muted = false
    localAudioPlayer.volume = 1
    localAudioPlayer.src = audioUrl
    localAudioPlayer.currentTime = 0
    try {
        await localAudioPlayer.play()
    } catch (e) {
        addMessage('Error: 网页音频被浏览器拦截，请点击页面后重试发送。', 'bot')
        throw e
    }
}

window.changeVoice = () => {}

window.changeQuality = (value) => {
    const root = document.getElementById('app-root')
    if (!root) return
    if (value === 'high') {
        root.style.maxWidth = '980px'
    } else if (value === 'ultra') {
        root.style.maxWidth = '1200px'
    } else {
        root.style.maxWidth = '450px'
    }
}

window.handleKeyPress = (event) => {
    if (event.key === 'Enter') {
        sendMessage()
    }
}

function addMessage(text, sender) {
    const container = document.getElementById('chat-container')
    const div = document.createElement('div')
    div.className = `message ${sender}`
    div.innerText = text
    container.appendChild(div)
    container.scrollTop = container.scrollHeight
}
