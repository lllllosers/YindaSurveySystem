<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { api } from "../api/http";
import { listProjects, listSurveyBatches, type Project, type SurveyBatch } from "../api/projects";
import { getMasterDataSnapshot, type MasterDataSnapshot } from "../api/masterData";
import { getOnlineFormDefinitions, type OnlineFormDefinition } from "../api/onlineEntries";
import { useAuthStore } from "../stores/auth";

type Report = { uid: string; filename: string; size: number };
type Handover = { uid: string; filename: string; status: string; summary: Record<string, unknown> };
type Candidate = { id: number; uid: string; project_uid: string; name: string; stage: string; errors: string[]; missing_media: string[];
  suspected_assets: string[]; receipt_count: number; action: { action: string } | null };
type RevisionCandidate = { uid: string; label: string; task: string; revision: number };
type Statistics = { engineering_count: number; survey_count: number; formal_count: number;
  pending_count: number; returned_count: number; by_type: Record<string, number>; by_grade: Record<string, number>;
  units: Array<{ uid: string; name: string; closed?: number; open?: number; assigned_scopes?: number; confirmed_scopes?: number; no_engineering?: number }> };
type ProjectDelivery = { report_required: boolean; can_close: boolean; reports: Report[];
  archive: { closed_at: string; reason: string; records: unknown[] } | null };

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const tab = ref(typeof route.query.tab === "string" ? route.query.tab : "projects");
const busy = ref(false);
const projects = ref<Project[]>([]);
const batches = ref<SurveyBatch[]>([]);
const master = ref<MasterDataSnapshot>();
const forms = ref<OnlineFormDefinition[]>([]);
const organizations = computed(() => [...(master.value?.departments ?? []), ...(master.value?.offices ?? [])]);
const stats = ref<Statistics>();
const selectedProject = ref(typeof route.query.project === "string" ? route.query.project : "");
const delivery = ref<ProjectDelivery>();
const runs = ref<Handover[]>([]);
const run = ref<Handover>();
const details = ref<Candidate[]>([]);
const picked = ref<Candidate[]>([]);
const runPage = ref(0);
const sourceUnit = ref("");
const sourceDb = ref<File>();
const sourceZip = ref<File>();
const assignee = ref("");
const notes = ref("");
const revisionCandidates = ref<RevisionCandidate[]>([]);
const correctiveRecord = ref("");
const formalVersions = ref<{ effective: { revision_no: number; status: string; record: unknown };
  history: Array<{ revision_no: number; status: string; record: unknown; evaluations: unknown[]; media: unknown[] }> }>();
const storage = ref<{ capacity_bytes: number; free_bytes: number; invalid_submissions: number }>();
const filters = reactive({ project_uid: "", survey_batch_uid: "", organization_unit_uid: "", canal_unit_uid: "", form_code: "", grade: "", search: "" });
const stages: Record<string, string> = { draft: "未完成", completed: "已完成录入", reported: "有接收入库凭据", unknown: "状态待核实" };
const countLabels: Record<string, string> = { new: "新增", duplicate: "重复", conflict: "冲突", missing: "缺失", failed: "失败" };
const statsLabels = [
  ["engineering_count", "有效工程"], ["survey_count", "调查记录"], ["formal_count", "正式成果"],
  ["pending_count", "待审核"], ["returned_count", "已退回"],
] as const;

function fail(error: unknown) {
  const info = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
  ElMessage.error(typeof info === "string" ? info : "操作失败，请检查输入和业务权限。");
}

async function work(action: () => Promise<void>) {
  busy.value = true;
  try { await action(); }
  catch (error) { if (error !== "cancel" && error !== "close") fail(error); }
  finally { busy.value = false; }
}

function params() { return Object.fromEntries(Object.entries(filters).filter(([, value]) => value)); }
function exportUrl(kind: string, extra: Record<string, string> = {}) {
  return `/api/v1/delivery/${kind}?${new URLSearchParams({ ...params(), ...extra })}`;
}
function fileOf(event: Event) { return (event.target as HTMLInputElement).files?.[0]; }

async function refreshRuns() { runs.value = (await api.get<Handover[]>("/handover")).data; }
async function refreshRun() {
  if (!run.value) return;
  const response = await api.get<Handover & { items: Candidate[] }>(`/handover/${run.value.uid}`, { params: { offset: runPage.value * 100 } });
  run.value = response.data;
  details.value = response.data.items;
  picked.value = [];
}
function chooseRun(value: Handover) {
  run.value = value;
  runPage.value = 0;
  void work(refreshRun);
}
function preview() {
  if (!sourceDb.value || !sourceUnit.value) return;
  void work(async () => {
    const form = new FormData();
    form.append("database", sourceDb.value!);
    form.append("unit_uid", sourceUnit.value);
    if (sourceZip.value) form.append("attachments", sourceZip.value);
    run.value = (await api.post<Handover>("/handover/preflight", form, { timeout: 0 })).data;
    runPage.value = 0;
    await refreshRun();
    await refreshRuns();
  });
}
function confirmImport() {
  void work(async () => {
    await ElMessageBox.confirm("确认登记候选记录及已下发的历史任务？正式成果由下一步确认。", "确认接续");
    await api.post(`/handover/${run.value!.uid}/confirm`, undefined, { timeout: 0 });
    await refreshRun();
    await refreshRuns();
  });
}
function resolve(action: "draft" | "formal") {
  const recordIds = picked.value.map((item) => item.id);
  void work(async () => {
    const response = await api.post<Array<{ ok: boolean; detail?: string }>>(`/handover/${run.value!.uid}/resolve`, {
      record_ids: recordIds, action, notes: notes.value, assignee: assignee.value || null,
    }, { timeout: 0 });
    const errors = response.data.filter((item) => !item.ok);
    if (errors.length) ElMessage.warning(`已处理 ${response.data.length - errors.length} 条。${errors[0].detail}`);
    else ElMessage.success(`已处理 ${response.data.length} 条`);
    await refreshRun();
  });
}
function enableHistoryProject(projectUid: string) {
  void work(async () => {
    const { value } = await ElMessageBox.prompt("填写接续项目的调查专班名称", "启用分级办理", {
      inputValidator: (input) => !!input.trim() || "请填写专班名称",
    });
    await api.post(`/handover/${run.value!.uid}/enable-project`, { project_uid: projectUid, team_name: value.trim() });
    ElMessage.success("已启用分级办理，可在项目人员中分配原责任单位账号");
  });
}
async function refreshDelivery() {
  delivery.value = selectedProject.value ? (await api.get<ProjectDelivery>(`/delivery/projects/${selectedProject.value}`)).data : undefined;
}
function uploadReport(event: Event) {
  const file = fileOf(event);
  if (!file) return;
  void work(async () => {
    const form = new FormData();
    form.append("file", file);
    await api.post(`/delivery/projects/${selectedProject.value}/reports`, form, { timeout: 0 });
    await refreshDelivery();
    ElMessage.success("报告已归档");
  });
}
async function promptReason(title: string) {
  const { value } = await ElMessageBox.prompt("填写原因或确认依据", title, {
    inputValidator: (input) => !!input.trim() || "请输入内容",
  });
  return value.trim();
}
function closeProject() {
  void work(async () => {
    const reason = await promptReason("确认项目结项");
    await api.post(`/delivery/projects/${selectedProject.value}/close`, { reason }, { timeout: 0 });
    await refreshDelivery();
    ElMessage.success("项目已结项");
  });
}
function setRequirement(value: unknown) {
  void work(async () => {
    await api.put(`/delivery/projects/${selectedProject.value}/requirements`, { report_required: Boolean(value) });
    await refreshDelivery();
  });
}
function beginRevision(item: RevisionCandidate) {
  void work(async () => {
    const reason = await promptReason("发起成果修订");
    const { data } = await api.post<{ entry_uid: string; task_uid: string }>(`/delivery/records/${item.uid}/revise`, { reason });
    await router.push({ path: "/online-entry", query: { task: data.task_uid, entry: data.entry_uid } });
  });
}
function loadVersions() {
  void work(async () => {
    formalVersions.value = (await api.get(`/delivery/records/${correctiveRecord.value.trim()}/versions`)).data;
  });
}
function voidRecord() {
  void work(async () => {
    const reason = await promptReason("授权作废正式成果");
    await api.post(`/delivery/records/${correctiveRecord.value.trim()}/void`, { reason });
    loadVersions();
  });
}
async function refreshStats() { stats.value = (await api.get<Statistics>("/delivery/statistics", { params: params() })).data; }
watch(selectedProject, () => { void work(refreshDelivery); });
watch(() => filters.project_uid, async (uid) => {
  filters.survey_batch_uid = "";
  try { batches.value = uid ? await listSurveyBatches(uid) : []; } catch (error) { fail(error); }
});
watch(() => route.query.tab, (value) => { if (typeof value === "string") tab.value = value; });
onMounted(() => work(async () => {
  projects.value = await listProjects();
  if (auth.hasPermission("master_data.read")) master.value = await getMasterDataSnapshot();
  if (auth.hasPermission("online_entries.read")) forms.value = await getOnlineFormDefinitions();
  if (auth.hasPermission("handover.manage")) await refreshRuns();
  if (auth.hasPermission("online_entries.write")) revisionCandidates.value = (await api.get<RevisionCandidate[]>("/delivery/revision-candidates")).data;
  if (auth.isAdmin) storage.value = (await api.get("/delivery/storage")).data;
  await refreshDelivery();
  if (tab.value === "stats" && auth.hasPermission("central_records.read")) await refreshStats();
}));
</script>

<template>
  <div class="module-header">
    <div><h1>成果交付</h1><p>接续 Desktop 资料，管理正式成果和项目归档。</p></div>
  </div>
  <el-card shadow="never" class="business-card" v-loading="busy">
    <el-tabs v-model="tab">
      <el-tab-pane v-if="auth.hasPermission('handover.manage')" label="Desktop 历史接续" name="handover">
        <el-form label-position="top">
          <el-form-item label="来源单位"><el-select v-model="sourceUnit" filterable allow-create default-first-option placeholder="选择单位或输入来源 UID">
            <el-option v-for="org in organizations" :key="org.stable_uid" :label="org.name" :value="org.stable_uid" />
          </el-select></el-form-item>
          <el-form-item label="Desktop 数据库备份"><input type="file" accept=".db,.sqlite,.sqlite3" @change="sourceDb = fileOf($event)" /></el-form-item>
          <el-form-item label="关联文件 ZIP，可包含 local_data/media"><input type="file" accept=".zip" @change="sourceZip = fileOf($event)" /></el-form-item>
          <el-button type="primary" :disabled="!sourceUnit || !sourceDb" @click="preview">预检备份</el-button>
          <el-button @click="router.push('/tasks')">接续原始 .ydtask</el-button>
          <el-button @click="router.push('/results')">接收原始 .ydresult</el-button>
        </el-form>
        <el-table :data="runs" empty-text="暂无接续批次" @row-click="chooseRun">
          <el-table-column prop="filename" label="接续批次" /><el-table-column label="状态"><template #default="{ row }">
            {{ row.status === 'preview' ? '待确认' : '已登记' }}
          </template></el-table-column>
        </el-table>
        <template v-if="run">
          <h2>{{ run.filename }}</h2>
          <el-tag v-for="(label, key) in countLabels" :key="key" class="count-tag">{{ label }} {{ run.summary[key] ?? 0 }}</el-tag>
          <el-tag class="count-tag">历史任务 {{ run.summary.tasks ?? 0 }}</el-tag>
          <el-button v-if="run.status === 'preview'" type="primary" @click="confirmImport">确认登记</el-button>
          <el-link :href="`/api/v1/handover/${run.uid}/source-index`" target="_blank">核对来源目录</el-link>
          <pre v-if="run.status === 'preview' && (run.summary.preflight_issues as unknown[])?.length" class="delivery-json">{{ JSON.stringify(run.summary.preflight_issues, null, 2) }}</pre>
          <template v-else>
            <pre v-if="run.summary.task_result" class="delivery-json">{{ JSON.stringify(run.summary.task_result, null, 2) }}</pre>
            <pre v-if="run.summary.workspace_result" class="delivery-json">{{ JSON.stringify(run.summary.workspace_result, null, 2) }}</pre>
            <el-table :data="details" @selection-change="picked = $event">
              <el-table-column type="selection" :selectable="(row: Candidate) => !row.action && !row.errors.length && !row.missing_media.length" />
              <el-table-column prop="name" label="调查对象" min-width="190" />
              <el-table-column label="状态" width="154"><template #default="{ row }">{{ row.action ? (row.action.action === 'formal' ? '已确认入库' : '已移交草稿') : stages[row.stage] }}</template></el-table-column>
              <el-table-column label="接续问题" min-width="250"><template #default="{ row }">
                {{ [...row.errors, ...row.missing_media.map((name: string) => '缺影像 ' + name), ...row.suspected_assets.map((uid: string) => '疑似重复 ' + uid)].join('；') || '—' }}
              </template></el-table-column>
              <el-table-column label="项目办理" width="140"><template #default="{ row }">
                <el-button v-if="row.project_uid && !row.errors.length" link @click="enableHistoryProject(row.project_uid)">启用分级办理</el-button>
              </template></el-table-column>
            </el-table>
            <el-button :disabled="!runPage" @click="runPage--; work(refreshRun)">上一页</el-button>
            <el-button :disabled="details.length < 100" @click="runPage++; work(refreshRun)">下一页</el-button>
            <el-form label-position="top">
              <el-form-item label="核对依据"><el-input v-model="notes" maxlength="2000" /></el-form-item>
              <el-form-item label="在办调查接收账号"><el-input v-model="assignee" placeholder="有原任务办理权限的账号" /></el-form-item>
              <el-button :disabled="!picked.length || !notes.trim()" type="primary" @click="resolve('formal')">核实后批量入库</el-button>
              <el-button :disabled="!picked.length || !notes.trim() || !assignee.trim()" @click="resolve('draft')">移交为 Web 草稿</el-button>
            </el-form>
          </template>
        </template>
      </el-tab-pane>
      <el-tab-pane v-if="auth.hasPermission('central_records.read')" label="统计与导出" name="stats">
        <el-form inline label-position="top">
          <el-form-item label="项目"><el-select v-model="filters.project_uid" filterable clearable><el-option v-for="p in projects" :key="p.project_uid" :label="p.name" :value="p.project_uid" /></el-select></el-form-item>
          <el-form-item label="批次"><el-select v-model="filters.survey_batch_uid" filterable clearable><el-option v-for="b in batches" :key="b.survey_batch_uid" :label="b.batch_name" :value="b.survey_batch_uid" /></el-select></el-form-item>
          <el-form-item label="组织单位"><el-select v-model="filters.organization_unit_uid" filterable clearable><el-option v-for="org in organizations" :key="org.stable_uid" :label="org.name" :value="org.stable_uid" /></el-select></el-form-item>
          <el-form-item label="渠道"><el-select v-model="filters.canal_unit_uid" filterable clearable><el-option v-for="canal in master?.canals ?? []" :key="canal.stable_uid" :label="canal.name" :value="canal.stable_uid" /></el-select></el-form-item>
          <el-form-item label="工程类型"><el-select v-model="filters.form_code" filterable clearable><el-option v-for="f in forms" :key="f.form_code" :label="f.form_name" :value="f.form_code" /></el-select></el-form-item>
          <el-form-item label="总体评价"><el-select v-model="filters.grade" clearable><el-option v-for="grade in ['A','B','C','D']" :key="grade" :label="grade" :value="grade" /></el-select></el-form-item>
          <el-form-item label="工程名称或编号"><el-input v-model="filters.search" clearable /></el-form-item>
        </el-form>
        <div class="delivery-actions">
          <el-button type="primary" @click="work(refreshStats)">统计当前筛选</el-button>
          <el-button @click="router.push({ path: '/central-records', query: params() })">查看匹配的正式成果</el-button>
          <el-link :href="exportUrl('statistics.csv')">导出汇总</el-link>
          <el-link :href="exportUrl('ledger.csv')">导出工程台账</el-link>
          <el-link :href="exportUrl('export.zip')">批量导出原表</el-link>
          <el-link :href="exportUrl('export.zip', { include_media: 'true' })">导出原表及影像</el-link>
        </div>
        <template v-if="stats">
          <div class="delivery-metrics"><el-statistic v-for="[key, label] in statsLabels" :key="key" :title="label" :value="stats[key]" /></div>
          <p>工程分类 <el-tag v-for="(count, label) in stats.by_type" :key="label" class="count-tag">{{ label }} {{ count }}</el-tag></p>
          <p>总体评价 <el-tag v-for="(count, label) in stats.by_grade" :key="label" class="count-tag">{{ label }} {{ count }}</el-tag></p>
          <el-table :data="stats.units">
            <el-table-column prop="name" label="单位" />
            <el-table-column v-for="field in [{key:'open',title:'待办结'},{key:'closed',title:'已办结'},{key:'assigned_scopes',title:'分派范围项次'},{key:'confirmed_scopes',title:'确认范围项次'},{key:'no_engineering',title:'无工程确认项次'}]" :key="field.key" :label="field.title">
              <template #default="{ row }">{{ row[field.key] ?? 0 }}</template>
            </el-table-column>
          </el-table>
        </template>
      </el-tab-pane>
      <el-tab-pane v-if="auth.hasPermission('online_entries.write') || auth.hasPermission('central_records.read')" label="成果修订" name="revisions">
        <el-table :data="revisionCandidates" empty-text="暂无由本账号负责的可修订成果">
          <el-table-column prop="label" label="成果编号" /><el-table-column prop="task" label="原任务" /><el-table-column prop="revision" label="版本" />
          <el-table-column label="操作"><template #default="{ row }"><el-button link type="primary" @click="beginRevision(row)">发起修订</el-button></template></el-table-column>
        </el-table>
        <template v-if="auth.hasPermission('central_records.read')">
          <el-input v-model="correctiveRecord" placeholder="正式调查记录 UID" />
          <el-button :disabled="!correctiveRecord.trim()" @click="loadVersions">查看正式历史版本</el-button>
          <el-button v-if="auth.isAdmin || auth.user?.business_roles?.includes('center')" :disabled="!formalVersions" type="danger" plain @click="voidRecord">授权作废</el-button>
          <template v-if="formalVersions">
            <p>当前版本 {{ formalVersions.effective.revision_no }} · {{ formalVersions.effective.status === 'voided' ? '已作废' : '有效' }}</p>
            <el-collapse><el-collapse-item v-for="(version, index) in formalVersions.history" :key="index" :title="`版本 ${version.revision_no}`">
              <pre class="delivery-json">{{ JSON.stringify(version, null, 2) }}</pre>
            </el-collapse-item></el-collapse>
          </template>
        </template>
      </el-tab-pane>
      <el-tab-pane label="项目结项" name="projects">
        <el-select v-model="selectedProject" placeholder="请选择项目" filterable clearable>
          <el-option v-for="p in projects" :key="p.project_uid" :label="p.name" :value="p.project_uid" />
        </el-select>
        <template v-if="delivery">
          <el-form label-position="top">
            <el-form-item label="项目结项要求"><el-checkbox :model-value="delivery.report_required" :disabled="!delivery.can_close || !!delivery.archive" @change="setRequirement">结项前必须上传调查报告</el-checkbox></el-form-item>
            <el-form-item v-if="delivery.can_close && !delivery.archive" label="上传 Word 或 PDF 调查报告"><input type="file" accept=".doc,.docx,.pdf" @change="uploadReport" /></el-form-item>
          </el-form>
          <ul v-if="delivery.reports.length">
            <li v-for="report in delivery.reports" :key="report.uid"><el-link :href="`/api/v1/delivery/projects/${selectedProject}/reports/${report.uid}`">{{ report.filename }}</el-link></li>
          </ul>
          <template v-if="delivery.archive">
            <p>已结项 · {{ delivery.archive.records.length }} 份固定成果 · {{ delivery.archive.reason }}</p>
            <el-link v-if="delivery.can_close && auth.hasPermission('central_records.read')" :href="`/api/v1/delivery/export.zip?archived=true&project_uid=${selectedProject}`">下载结项归档包</el-link>
          </template>
          <el-button v-else-if="delivery.can_close" type="primary" @click="closeProject">检查并确认结项</el-button>
        </template>
        <p v-if="storage">存储剩余 {{ (storage.free_bytes / 1024**3).toFixed(1) }} GiB · 异常成果包 {{ storage.invalid_submissions }} 份</p>
      </el-tab-pane>
    </el-tabs>
  </el-card>
</template>

<style scoped>
.delivery-actions { display: flex; flex-wrap: wrap; gap: 16px; align-items: center; }
.delivery-metrics { display: flex; flex-wrap: wrap; gap: 26px; margin: 16px 0; }
.count-tag { margin: 2px 5px; }
.delivery-json { white-space: pre-wrap; max-height: 300px; overflow: auto; }
.el-form { margin: 16px 0; }
.el-select { min-width: 170px; }
</style>
