<template>
  <div class="min-h-screen p-4 md:p-6">
    <div class="max-w-6xl mx-auto">
      <div class="nav-glass rounded-2xl shadow-lg mb-6 px-6 py-3.5 flex items-center justify-between gap-4">
        <div class="flex items-center gap-3">
          <div class="w-9 h-9 rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 flex items-center justify-center shadow-lg shadow-blue-500/20">
            <span class="text-lg">✍️</span>
          </div>
          <div>
            <div class="flex items-center gap-2">
              <span class="text-xl font-bold text-white tracking-tight">VoxRec</span>
              <span class="text-[10px] uppercase tracking-[0.2em] text-blue-300/70">Editor</span>
            </div>
            <p class="text-xs text-gray-500 truncate max-w-[420px]">{{ topic }}</p>
          </div>
        </div>
        <div class="flex items-center gap-2">
          <button class="nav-action-btn text-gray-300" @click="$emit('back')">← 返回播放器</button>
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <aside class="lg:col-span-1">
          <div class="sticky top-4 rounded-2xl border border-white/10 bg-gray-900/60 p-5">
            <p class="text-[10px] uppercase tracking-[0.2em] text-gray-500">当前成片</p>
            <audio class="w-full mt-3" :src="localAudioUrl" controls></audio>

            <div v-if="podcastStale" class="mt-4 rounded-xl border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-xs text-amber-200">
              台词已修改，当前音频尚未包含最新内容
            </div>

            <div v-if="timingRows.length || totalMs" class="mt-4 rounded-xl border border-white/10 bg-black/20 p-3">
              <p class="text-[10px] uppercase tracking-[0.2em] text-gray-500">制作信息</p>
              <div class="mt-2 flex flex-col gap-1 text-[11px] text-gray-400">
                <div v-for="row in timingRows" :key="row.key" class="flex justify-between">
                  <span>{{ row.label }}</span>
                  <span class="font-mono">{{ (row.ms / 1000).toFixed(1) }}s</span>
                </div>
                <div v-if="totalMs" class="flex justify-between border-t border-white/10 pt-1 text-gray-300">
                  <span>总计</span>
                  <span class="font-mono">{{ ((totalMs || 0) / 1000).toFixed(1) }}s</span>
                </div>
              </div>
              <p v-if="job?.counts?.turns" class="mt-2 text-[10px] text-gray-500">
                {{ job?.counts?.turns }} 句对话 · TTS {{ job?.counts?.tts_calls || 0 }} 次
              </p>
            </div>

            <button
              class="mt-4 w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-gray-200 hover:bg-white/10 disabled:opacity-50"
              :disabled="resynthesizing || regenerating !== null"
              @click="handleResynthesize"
            >
              {{ resynthesizing ? "正在重新合成..." : "用现有音频重新合成" }}
            </button>

            <p class="mt-4 text-[11px] leading-relaxed text-gray-500">
              编辑后先保存，再点该句的“重生成”只更新这一句；未修改的音频不会变化。
            </p>
          </div>
        </aside>

        <main class="lg:col-span-2 flex flex-col gap-3">
          <div v-if="loading" class="rounded-2xl border border-white/10 bg-gray-900/60 p-8 text-center text-gray-400">
            正在加载脚本...
          </div>

          <div v-else-if="error" class="rounded-2xl border border-red-400/30 bg-red-500/10 p-4 text-sm text-red-200">
            {{ error }}
          </div>

          <div
            v-for="turn in turns"
            :key="turn.index"
            class="rounded-2xl border border-white/10 bg-gray-900/50 p-4"
              :class="{ 'border-amber-400/30': turn.edited }"
          >
            <div class="flex items-center gap-2 mb-3">
              <span
                class="rounded-full px-2.5 py-1 text-[11px] font-semibold"
                :class="turn.role === 'Guest' ? 'bg-emerald-400/15 text-emerald-300' : 'bg-blue-400/15 text-blue-300'"
              >
                {{ turn.role }}
              </span>
              <span class="text-[11px] text-gray-500">#{{ turn.index + 1 }}</span>
              <span v-if="turn.duration_ms" class="text-[11px] text-gray-500">
                {{ (turn.duration_ms / 1000).toFixed(1) }}s
              </span>
              <span v-if="turn.edited" class="text-[11px] text-amber-300">已编辑</span>
              <span class="ml-auto text-[11px] text-gray-600">rev {{ turn.tts_revision }}</span>
            </div>

            <textarea
              v-model="turn.content"
              rows="3"
              class="w-full resize-y rounded-xl border border-white/10 bg-black/30 px-3 py-2 text-sm text-gray-100 outline-none focus:border-blue-400/50"
              placeholder="台词内容"
            ></textarea>

            <div class="mt-2 grid grid-cols-2 gap-2">
              <input
                v-model="turn.emotion"
                class="rounded-xl border border-white/10 bg-black/20 px-3 py-2 text-xs text-gray-300 outline-none focus:border-blue-400/40"
                placeholder="情绪（可选）"
              />
              <input
                v-model="turn.audio_tag"
                class="rounded-xl border border-white/10 bg-black/20 px-3 py-2 text-xs text-gray-300 outline-none focus:border-blue-400/40"
                placeholder="音频标签（可选）"
              />
            </div>

            <div class="mt-3 flex items-center gap-2">
              <button
                class="rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-gray-200 hover:bg-white/10 disabled:opacity-50"
                :disabled="saving === turn.index || regenerating !== null"
                @click="handleSave(turn.index)"
              >
                {{ saving === turn.index ? "保存中..." : "保存" }}
              </button>
              <button
                class="rounded-lg bg-blue-500 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-400 disabled:opacity-50"
                :disabled="regenerating !== null || !turn.content.trim()"
                @click="handleRegenerate(turn.index)"
              >
                {{ regenerating === turn.index ? "重生成中..." : "重生成这一句" }}
              </button>
              <span v-if="turn.status === 'failed'" class="text-[11px] text-red-300">该句音频生成失败</span>
            </div>
          </div>
        </main>
      </div>
    </div>
  </div>
</template>

<script lang="ts" setup>
import { computed, onMounted, ref } from "vue";
import {
  API_BASE_URL,
  getJobDetail,
  getJobScript,
  regenerateJobTurn,
  resynthesizeJob,
  updateJobTurn,
  type JobRecord,
  type ScriptTurn
} from "../services/api";

const props = defineProps<{
  jobId: string;
  topic: string;
  audioUrl: string;
}>();

const emit = defineEmits<{
  back: [];
  podcastUpdated: [url: string];
}>();

const turns = ref<ScriptTurn[]>([]);
const job = ref<JobRecord | null>(null);
const loading = ref(true);
const error = ref("");
const saving = ref<number | null>(null);
const regenerating = ref<number | null>(null);
const resynthesizing = ref(false);
const podcastStale = ref(false);
const localAudioUrl = ref(props.audioUrl);

const TIMING_LABELS: Record<string, string> = {
  research: "研究",
  report: "报告",
  script: "脚本",
  audio: "语音",
  synthesis: "合成",
  regenerate_tts: "上次单句 TTS",
  regenerate_synthesis: "上次单句合成",
  resynthesis: "上次重新合成"
};

const timingRows = computed(() => {
  const timings = job.value?.timings || {};
  return Object.entries(TIMING_LABELS)
    .filter(([key]) => typeof timings[key] === "number")
    .map(([key, label]) => ({ key, label, ms: timings[key] }));
});

const totalMs = computed(() => {
  const value = job.value?.timings?.total;
  return typeof value === "number" ? value : null;
});

function absoluteUrl(url: string): string {
  return url.startsWith("http") ? url : `${API_BASE_URL}${url}`;
}

function withCacheBust(url: string): string {
  return `${absoluteUrl(url)}${url.includes("?") ? "&" : "?"}v=${Date.now()}`;
}

function replaceTurn(next: ScriptTurn) {
  const index = turns.value.findIndex(turn => turn.index === next.index);
  if (index >= 0) {
    turns.value[index] = next;
  }
}

async function loadScript() {
  loading.value = true;
  error.value = "";
  try {
    const payload = await getJobScript(props.jobId);
    turns.value = payload.turns;
    podcastStale.value = payload.podcast_stale;
    try {
      const detail = await getJobDetail(props.jobId);
      job.value = detail.job;
    } catch {
      job.value = null;
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

function patchFromTurn(turn: ScriptTurn) {
  return {
    content: turn.content.trim(),
    emotion: turn.emotion?.trim() || null,
    audio_tag: turn.audio_tag?.trim() || null
  };
}

async function handleSave(index: number) {
  const turn = turns.value.find(item => item.index === index);
  if (!turn) return;
  if (!turn.content.trim()) {
    error.value = "台词不能为空";
    return;
  }
  saving.value = index;
  error.value = "";
  try {
    const result = await updateJobTurn(props.jobId, index, patchFromTurn(turn));
    replaceTurn(result.turn);
    podcastStale.value = result.podcast_stale;
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    saving.value = null;
  }
}

async function handleRegenerate(index: number) {
  const turn = turns.value.find(item => item.index === index);
  if (!turn) return;
  if (!turn.content.trim()) {
    error.value = "台词不能为空";
    return;
  }
  regenerating.value = index;
  error.value = "";
  try {
    const saved = await updateJobTurn(props.jobId, index, patchFromTurn(turn));
    replaceTurn(saved.turn);
    const result = await regenerateJobTurn(props.jobId, index);
    replaceTurn(result.turn);
    podcastStale.value = result.podcast_stale;
    localAudioUrl.value = withCacheBust(result.podcast.url);
    emit("podcastUpdated", localAudioUrl.value);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    regenerating.value = null;
  }
}

async function handleResynthesize() {
  resynthesizing.value = true;
  error.value = "";
  try {
    const result = await resynthesizeJob(props.jobId);
    podcastStale.value = result.podcast_stale;
    localAudioUrl.value = withCacheBust(result.podcast.url);
    emit("podcastUpdated", localAudioUrl.value);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    resynthesizing.value = false;
  }
}

onMounted(loadScript);
</script>
