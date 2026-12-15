<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { Edit, Plus, Refresh, UploadFilled, View } from "@element-plus/icons-vue";
import { ElMessage, ElMessageBox } from "element-plus";

import {
  createOnlineEntry,
  deleteOnlineEntry,
  deleteOnlineMedia,
  getOnlineFormDefinitions,
  getOnlineEntry,
  listOnlineEntries,
  onlineMediaUrl,
  submitOnlineEntry,
  submitOnlineBatch,
  reviewStageLabels,
  updateOnlineEntry,
  uploadOnlineMedia,
  type FormField,
  type OnlineEntry,
  type OnlineEntryStatus,
  type OnlineFormDefinition,
} from "../api/onlineEntries";
import { getSurveyTask, listSurveyTasks, listTaskAssets, type EngineeringAsset, type FrozenScope, type SurveyTask, type SurveyTaskDetail } from "../api/surveyTasks";
import { useAuthStore } from "../stores/auth";

interface EntryEvaluation {
  item_code: string;
  category: string;
  item_name: string;
  grade: string;
  description: string;
  remark: string;
}

const auth = useAuthStore();
const route = useRoute();
const loading = ref(false);
const saving = ref(false);
const drawerVisible = ref(false);
const detailVisible = ref(false);
const entries = ref<OnlineEntry[]>([]);
const mineOnly = ref(auth.hasPermission("online_entries.write"));
const allowedStatuses: OnlineEntryStatus[] = ["draft", "submitted", "accepted", "rejected", "imported"];
const initialStatus = typeof route.query.status === "string" ? route.query.status : "";
const statusFilter = ref(allowedStatuses.includes(initialStatus as OnlineEntryStatus) ? initialStatus : "");
const pageNumber = ref(1);
const pageSize = 20;
const total = ref(0);
const summary = ref<Record<OnlineEntryStatus, number>>({ draft: 0, submitted: 0, accepted: 0, rejected: 0, imported: 0 });
const tasks = ref<SurveyTask[]>([]);
const taskDetail = ref<SurveyTaskDetail | null>(null);
const definitions = ref<OnlineFormDefinition[]>([]);
const selectedEntry = ref<OnlineEntry | null>(null);
const editingUid = ref("");
const mediaInput = ref<HTMLInputElement>();
const uploadingMedia = ref(false);
const uploadProgress = ref(0);
const uploadName = ref("");
const retryUploads = new Map<string, string>();
const picked = ref<OnlineEntry[]>([]);
const assetOptions = ref<EngineeringAsset[]>([]);
const assetUid = ref("");
const taskFilter = typeof route.query.task === "string" ? route.query.task : undefined;
const selector = reactive({ task_uid: "", management_scope_uid: "", form_code: "" });
const formData = ref<Record<string, unknown>>({});
const evaluations = ref<EntryEvaluation[]>([]);
const conclusion = reactive({
  survey_date: "",
  overall_grade: "",
  survey_comment: "",
  surveyor_signatures: "",
  water_office_manager_signature: "",
  engineering_section_chief_signature: "",
  department_head_signature: "",
});

const canWrite = computed(() => auth.hasPermission("online_entries.write") && (!auth.isAdmin ||
  auth.user?.business_roles?.some((role) => role === "office_head" || role === "surveyor" || role === "center")));
const activeTasks = computed(() => tasks.value.filter((item) =>
  !["draft", "pending_close", "cancelled", "closed"].includes(item.status) && (!item.managed || item.can_handle),
));
const availableDefinitions = computed(() => definitions.value.filter((item) => taskDetail.value?.form_codes.includes(item.form_code)));
const selectedDefinition = computed(() => definitions.value.find((item) => item.form_code === selector.form_code) ?? null);
const fieldMap = computed(() => new Map(selectedDefinition.value?.fields.map((item) => [item.key, item]) ?? []));
const scopes = computed(() => taskDetail.value?.frozen_scopes ?? []);
const editable = computed(() => !selectedEntry.value || ["draft", "rejected"].includes(selectedEntry.value.status));

const statusLabels: Record<string, string> = {
  draft: "草稿",
  submitted: "待审核",
  accepted: "审核通过",
  rejected: "已退回",
  imported: "已入正式库",
};
const statusTypes: Record<string, "info" | "warning" | "success" | "danger"> = {
  draft: "info",
  submitted: "warning",
  accepted: "success",
  rejected: "danger",
  imported: "success",
};

function errorMessage(error: unknown, fallback: string) {
  const detail = (error as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
  return typeof detail === "string" && detail ? detail : fallback;
}

function formatTime(value: string | null) {
  return value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
}

function formatSize(value: number) {
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

function rangeText(scope: FrozenScope) {
  if (scope.range_mode === "whole") return "全段";
  if (scope.range_mode === "segment_unknown") return "分段（桩号待定）";
  return `${scope.start_stake_text ?? "-"} — ${scope.end_stake_text ?? "-"}`;
}

function fieldOf(key: string): FormField | undefined {
  return fieldMap.value.get(key);
}

function selectedStandard(item: EntryEvaluation): string {
  return selectedDefinition.value?.evaluation_items
    .find((candidate) => candidate.item_code === item.item_code)
    ?.standards[item.grade] ?? "";
}

async function loadAll() {
  loading.value = true;
  picked.value = [];
  try {
    let [entryPage, taskPage, formDefinitions] = await Promise.all([
      listOnlineEntries({ task_uid: taskFilter, status: statusFilter.value || undefined, mine: mineOnly.value, limit: pageSize, offset: (pageNumber.value - 1) * pageSize }),
      listSurveyTasks({ limit: 200 }),
      getOnlineFormDefinitions(),
    ]);
    if (pageNumber.value > 1 && entryPage.items.length === 0) {
      pageNumber.value = Math.max(1, Math.ceil(entryPage.total / pageSize));
      entryPage = await listOnlineEntries({ task_uid: taskFilter, status: statusFilter.value || undefined, mine: mineOnly.value, limit: pageSize, offset: (pageNumber.value - 1) * pageSize });
    }
    entries.value = entryPage.items;
    total.value = entryPage.total;
    summary.value = entryPage.summary;
    tasks.value = taskPage.items;
    definitions.value = formDefinitions;
  } catch (error) {
    ElMessage.error(errorMessage(error, "在线调查记录加载失败，请稍后重试"));
  } finally {
    loading.value = false;
  }
}

async function changeStatus() {
  pageNumber.value = 1;
  await loadAll();
}

async function changePage(page: number) {
  pageNumber.value = page;
  await loadAll();
}

function resetContent() {
  formData.value = {};
  evaluations.value = [];
  Object.assign(conclusion, {
    survey_date: new Date().toISOString().slice(0, 10),
    overall_grade: "",
    survey_comment: "",
    surveyor_signatures: "",
    water_office_manager_signature: "",
    engineering_section_chief_signature: "",
    department_head_signature: "",
  });
}

function initializeEvaluations(definition: OnlineFormDefinition) {
  evaluations.value = definition.evaluation_items.map((item) => ({
    item_code: item.item_code,
    category: item.category,
    item_name: item.item_name,
    grade: "",
    description: "",
    remark: "",
  }));
}

async function openCreate() {
  editingUid.value = "";
  assetUid.value = "";
  assetOptions.value = [];
  selectedEntry.value = null;
  Object.assign(selector, { task_uid: "", management_scope_uid: "", form_code: "" });
  taskDetail.value = null;
  resetContent();
  if (taskFilter) {
    selector.task_uid = taskFilter;
    const task = await onTaskChange();
    if (task?.frozen_scopes.length === 1) selector.management_scope_uid = task.frozen_scopes[0].management_scope_uid;
    if (task?.form_codes.length === 1) selector.form_code = task.form_codes[0];
    onFormChange();
  }
  drawerVisible.value = true;
}

async function onTaskChange() {
  selector.management_scope_uid = "";
  selector.form_code = "";
  assetUid.value = "";
  assetOptions.value = [];
  const task = selector.task_uid ? await getSurveyTask(selector.task_uid) : null;
  taskDetail.value = task;
  return task;
}

function onFormChange() {
  assetUid.value = "";
  resetContent();
  if (selectedDefinition.value) initializeEvaluations(selectedDefinition.value);
  void loadAssets();
}

async function loadAssets(search = "") {
  const { task_uid, management_scope_uid, form_code } = selector;
  if (!task_uid || !form_code || !management_scope_uid) { assetOptions.value = []; return; }
  try {
    const options = await listTaskAssets(task_uid, { scope_uid: management_scope_uid, form_code, search });
    if (selector.task_uid === task_uid && selector.management_scope_uid === management_scope_uid && selector.form_code === form_code) {
      assetOptions.value = options;
    }
  } catch (error) { ElMessage.error(errorMessage(error, "工程档案查询失败")); }
}

function chooseAsset(uid: string) {
  const asset = assetOptions.value.find((item) => item.engineering_asset_uid === uid);
  if (asset && selectedDefinition.value) formData.value[selectedDefinition.value.asset_name_field] = asset.asset_name;
}

async function openEdit(row: OnlineEntry) {
  try { row = await getOnlineEntry(row.entry_uid); }
  catch (error) { ElMessage.error(errorMessage(error, "调查记录读取失败")); return; }
  selectedEntry.value = row;
  assetUid.value = row.engineering_asset_uid ?? "";
  editingUid.value = row.entry_uid;
  Object.assign(selector, {
    task_uid: row.task_uid,
    management_scope_uid: row.management_scope_uid,
    form_code: row.form_code,
  });
  taskDetail.value = await getSurveyTask(row.task_uid);
  await loadAssets();
  formData.value = { ...row.form_data };
  const definition = definitions.value.find((item) => item.form_code === row.form_code);
  const saved = new Map(row.evaluations.map((item) => [String(item.item_code), item]));
  evaluations.value = (definition?.evaluation_items ?? []).map((item) => ({
    item_code: item.item_code,
    category: item.category,
    item_name: item.item_name,
    grade: String(saved.get(item.item_code)?.grade ?? ""),
    description: String(saved.get(item.item_code)?.description ?? ""),
    remark: String(saved.get(item.item_code)?.remark ?? ""),
  }));
  Object.assign(conclusion, {
    survey_date: String(row.conclusion.survey_date ?? ""),
    overall_grade: String(row.conclusion.overall_grade ?? ""),
    survey_comment: String(row.conclusion.survey_comment ?? ""),
    surveyor_signatures: String(row.conclusion.surveyor_signatures ?? ""),
    water_office_manager_signature: String(row.conclusion.water_office_manager_signature ?? ""),
    engineering_section_chief_signature: String(row.conclusion.engineering_section_chief_signature ?? ""),
    department_head_signature: String(row.conclusion.department_head_signature ?? ""),
  });
  drawerVisible.value = true;
}

function contentPayload() {
  return {
    form_data: { ...formData.value },
    evaluations: evaluations.value.map((item) => ({ ...item })),
    conclusion: { ...conclusion },
  };
}

async function saveDraft(showMessage = true): Promise<OnlineEntry | null> {
  if (!selector.task_uid || !selector.management_scope_uid || !selector.form_code) {
    ElMessage.warning("请先选择调查任务、调查范围和调查表");
    return null;
  }
  saving.value = true;
  try {
    const row = editingUid.value
      ? await updateOnlineEntry(editingUid.value, { ...contentPayload(), revision_no: selectedEntry.value!.revision_no,
          engineering_asset_uid: assetUid.value || null })
      : await createOnlineEntry({
          task_uid: selector.task_uid,
          management_scope_uid: selector.management_scope_uid,
          form_code: selector.form_code,
          engineering_asset_uid: assetUid.value || null,
          ...contentPayload(),
        });
    editingUid.value = row.entry_uid;
    selectedEntry.value = row;
    if (!assetUid.value && row.asset_name && assetOptions.value.some((item) => item.asset_name === row.asset_name)) {
      ElMessage.warning("发现同名工程，请核对是否应复用已有档案。");
    }
    if (showMessage) ElMessage.success("草稿已保存");
    await loadAll();
    return row;
  } catch (error) {
    ElMessage.error(errorMessage(error, "草稿保存失败，请稍后重试"));
    return null;
  } finally {
    saving.value = false;
  }
}

async function chooseMedia() {
  if (!editingUid.value) {
    const row = await saveDraft(false);
    if (!row) return;
    ElMessage.success("草稿已保存，现在可以添加现场影像");
  }
  mediaInput.value?.click();
}

async function addSelectedMedia(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (!files.length || !selectedEntry.value || !editingUid.value) return;
  uploadingMedia.value = true;
  let success = 0;
  for (const file of files) {
    try {
      const current = selectedEntry.value;
      if (!current) break;
      const retryKey = [current.entry_uid, file.name, file.size, file.lastModified].join(":");
      const uid = retryUploads.get(retryKey) ?? Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
      retryUploads.set(retryKey, uid);
      uploadName.value = file.name;
      uploadProgress.value = 0;
      const item = await uploadOnlineMedia(current, file, uid, (loaded) => {
        uploadProgress.value = file.size ? Math.min(100, Math.round(100 * loaded / file.size)) : 0;
      });
      if (!current.media.some((media) => media.media_uid === item.media_uid)) current.media.push(item);
      current.revision_no = item.entry_revision;
      retryUploads.delete(retryKey);
      success += 1;
    } catch (error) {
      ElMessage.error(`${file.name}：${errorMessage(error, "影像上传失败")}`);
    }
  }
  uploadingMedia.value = false;
  if (success) ElMessage.success(`已添加 ${success} 个现场影像`);
  await loadAll();
}

function openMedia(mediaUid: string) {
  if (editingUid.value) window.open(onlineMediaUrl(editingUid.value, mediaUid), "_blank");
}

function openEntryMedia(entryUid: string, mediaUid: string) {
  window.open(onlineMediaUrl(entryUid, mediaUid), "_blank");
}

async function removeMedia(mediaUid: string) {
  if (!editingUid.value) return;
  try {
    await ElMessageBox.confirm("确认删除这个现场影像吗？", "删除影像", { type: "warning" });
    if (!selectedEntry.value) return;
    await deleteOnlineMedia(selectedEntry.value, mediaUid);
    selectedEntry.value = await getOnlineEntry(editingUid.value);
    ElMessage.success("影像已删除");
    await loadAll();
  } catch (error) {
    if (error === "cancel" || error === "close") return;
    ElMessage.error(errorMessage(error, "影像删除失败"));
  }
}

async function removeDraft(row: OnlineEntry) {
  try {
    await ElMessageBox.confirm(`删除“${row.asset_name || row.form_name}”的未提交草稿及影像？`, "删除草稿", { type: "warning", confirmButtonText: "删除" });
    await deleteOnlineEntry(row);
    ElMessage.success("草稿已删除");
    await loadAll();
  } catch (error) {
    if (error !== "cancel" && error !== "close") ElMessage.error(errorMessage(error, "草稿删除失败"));
  }
}

function localSubmitError(): string | null {
  const definition = selectedDefinition.value;
  if (!definition) return "请先选择调查表";
  const missingField = definition.fields.find(
    (field) => field.required && (formData.value[field.key] === undefined || String(formData.value[field.key] ?? "").trim() === ""),
  );
  if (missingField) return `请填写“${missingField.display_label}”`;
  const missingEvaluation = evaluations.value.find((item) => !item.grade);
  if (missingEvaluation) return `请完成“${missingEvaluation.item_name}”的评价`;
  if (!conclusion.survey_date) return "请选择调查日期";
  if (!conclusion.overall_grade) return "请选择总体评价";
  if (!conclusion.surveyor_signatures.trim()) return "请填写调查人员";
  if (!conclusion.survey_comment.trim()) return "请填写调查意见与建议";
  return null;
}

async function saveAndSubmit() {
  const problem = localSubmitError();
  if (problem) {
    ElMessage.warning(problem);
    return;
  }
  try {
    await ElMessageBox.confirm(
      "提交后本条记录将进入审核，审核前不能继续修改。确认提交吗？",
      "提交调查记录",
      { type: "warning", confirmButtonText: "确认提交", cancelButtonText: "继续检查" },
    );
  } catch {
    return;
  }
  const row = await saveDraft(false);
  if (!row) return;
  saving.value = true;
  try {
    await submitOnlineEntry(row);
    ElMessage.success("调查记录已提交审核");
    drawerVisible.value = false;
    await loadAll();
  } catch (error) {
    ElMessage.error(errorMessage(error, "提交失败，请检查必填内容"));
  } finally {
    saving.value = false;
  }
}

async function submitSelected() {
  if (!picked.value.length) return;
  try {
    const rows = [...picked.value];
    await ElMessageBox.confirm(`提交已选择的 ${rows.length} 条调查记录？`, "分批提交", { type: "warning" });
    const results = await submitOnlineBatch(rows);
    const failed = results.filter((item) => !item.ok);
    if (failed.length) ElMessage.warning(`成功 ${results.length - failed.length} 条。${failed[0].error}`);
    else ElMessage.success(`已提交 ${results.length} 条`);
    await loadAll();
  } catch (error) {
    if (error !== "cancel" && error !== "close") ElMessage.error(errorMessage(error, "分批提交失败"));
  }
}

function openDetail(row: OnlineEntry) {
  selectedEntry.value = row;
  detailVisible.value = true;
}

watch(() => route.query.entry_uid, async (uid) => {
  if (typeof uid !== "string") return;
  try { openDetail(await getOnlineEntry(uid)); }
  catch (error) { ElMessage.error(errorMessage(error, "调查记录无权访问或已不存在")); }
}, { immediate: true });

onMounted(async () => {
  await loadAll();
  if (typeof route.query.entry === "string" && canWrite.value) {
    try { await openEdit(await getOnlineEntry(route.query.entry)); }
    catch (error) { ElMessage.error(errorMessage(error, "修订草稿读取失败")); }
  } else if (route.query.new === "1" && canWrite.value) await openCreate();
});
</script>

<template>
  <div class="module-header online-entry-header">
    <div>
      <div class="eyebrow">在线补录与内业填报</div>
      <h1>{{ canWrite ? "调查数据录入" : "在线调查记录" }}</h1>
      <p>{{ canWrite ? "在办公室或有网络的环境中直接填写调查记录；现场离线调查仍使用桌面端。" : "查看在线调查记录及其审核状态。" }}</p>
    </div>
    <div class="header-actions">
      <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      <el-button v-if="canWrite" type="primary" :icon="Plus" @click="openCreate">新建调查记录</el-button>
      <el-button v-if="auth.hasPermission('online_entries.review')" @click="$router.push('/online-reviews')">前往在线审核</el-button>
    </div>
  </div>

  <el-alert
    class="linkage-alert"
    title="Web 与桌面端不是两套账：二者使用同一任务和基础资料，记录只有审核进入中心正式成果库后才成为正式数据。"
    type="success"
    :closable="false"
    show-icon
  />

  <div class="entry-collaboration-strip">
    <div>
      <b>桌面端录入</b>
      <span>适合现场离线采集，完成后导出成果文件并回传中心审核</span>
    </div>
    <i>→</i>
    <div class="center-truth">
      <b>中心正式成果库</b>
      <span>唯一正式依据，统一查重、审核、留痕和汇总</span>
    </div>
    <i>←</i>
    <div>
      <b>Web 在线录入</b>
      <span>适合办公室补录，提交后经审核直接进入同一正式成果库</span>
    </div>
  </div>

  <div class="entry-stat-row">
    <div><span>全部记录</span><strong>{{ Object.values(summary).reduce((sum, count) => sum + count, 0) }}</strong></div>
    <div><span>正在填写</span><strong>{{ summary.draft + summary.rejected }}</strong></div>
    <div><span>等待审核</span><strong>{{ summary.submitted }}</strong></div>
    <div><span>已入正式库</span><strong>{{ summary.imported }}</strong></div>
  </div>

  <el-card shadow="never" class="business-card entry-list-card">
    <template #header>
      <div class="card-header">
        <span>在线调查记录</span>
        <el-switch v-if="canWrite" v-model="mineOnly" active-text="只看我录入" inactive-text="全部记录" @change="changeStatus" />
        <el-select v-model="statusFilter" placeholder="全部状态" clearable style="width: 150px" @change="changeStatus">
          <el-option v-for="status in allowedStatuses" :key="status" :label="statusLabels[status]" :value="status" />
        </el-select>
      </div>
    </template>
    <el-button v-if="canWrite" :disabled="!picked.length" @click="submitSelected">提交已选择记录</el-button>
    <el-table v-loading="loading" :data="entries" stripe @selection-change="picked = $event">
      <el-table-column v-if="canWrite" type="selection" width="46" :selectable="(row: OnlineEntry) => ['draft','rejected'].includes(row.status) && row.created_by_username === auth.user?.username" />
      <el-table-column label="调查对象" min-width="220">
        <template #default="{ row }">
          <div class="task-name">{{ row.asset_name || "尚未填写名称" }}</div>
          <div class="result-secondary">{{ row.form_name }}</div>
        </template>
      </el-table-column>
      <el-table-column label="所属任务" min-width="210">
        <template #default="{ row }">
          <div>{{ row.task_name }}</div>
          <div class="result-secondary">{{ row.project_name }} · {{ row.batch_name }}</div>
        </template>
      </el-table-column>
      <el-table-column label="调查范围" min-width="180">
        <template #default="{ row }">
          <div>{{ row.canal_name }}</div>
          <div class="result-secondary">{{ row.organization_name }}</div>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="120">
        <template #default="{ row }"><el-tag :type="statusTypes[row.status]">{{ statusLabels[row.status] }}</el-tag></template>
      </el-table-column>
      <el-table-column label="最近更新" width="175">
        <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="310" fixed="right">
        <template #default="{ row }">
          <el-button link :icon="View" @click="openDetail(row)">查看</el-button>
          <el-button
            v-if="canWrite && ['draft', 'rejected'].includes(row.status) && row.created_by_username === auth.user?.username"
            link type="primary" :icon="Edit" @click="openEdit(row)"
          >继续填写</el-button>
          <el-button v-if="canWrite && row.status === 'draft' && row.created_by_username === auth.user?.username" link type="danger" @click="removeDraft(row)">删除草稿</el-button>
        </template>
      </el-table-column>
      <template #empty>
        <div class="business-empty compact">
          <div class="business-empty-mark">录</div>
          <h3>还没有在线调查记录</h3>
          <p v-if="activeTasks.length">可以从已下发任务中选择渠道和调查表开始录入；现场无网络时仍使用桌面端采集。</p>
          <p v-else>在线录入必须关联已经下发的调查任务，请先到任务中心建立任务。</p>
          <div class="empty-actions">
            <el-button v-if="canWrite && activeTasks.length" type="primary" :icon="Plus" @click="openCreate">新建调查记录</el-button>
            <el-button v-else type="primary" @click="$router.push('/tasks')">前往任务中心</el-button>
          </div>
        </div>
      </template>
    </el-table>
    <el-pagination
      v-if="total > pageSize"
      v-model:current-page="pageNumber"
      :page-size="pageSize"
      :total="total"
      layout="total, prev, pager, next"
      class="entry-pagination"
      @current-change="changePage"
    />
  </el-card>

  <el-drawer v-model="drawerVisible" :title="editingUid ? '填写调查记录' : '新建调查记录'" size="78%" destroy-on-close>
    <div class="entry-editor">
      <el-card shadow="never" class="entry-context-card">
        <div class="entry-context-grid">
          <div>
            <label>调查任务</label>
            <el-select v-model="selector.task_uid" filterable placeholder="选择已下发的调查任务" :disabled="Boolean(editingUid)" @change="onTaskChange">
              <el-option v-for="item in activeTasks" :key="item.task_uid" :label="`${item.task_name} · ${item.organization_name}`" :value="item.task_uid" />
            </el-select>
          </div>
          <div>
            <label>调查范围</label>
            <el-select v-model="selector.management_scope_uid" filterable placeholder="选择渠道和分管范围" :disabled="Boolean(editingUid) || !selector.task_uid" @change="assetUid = ''; loadAssets()">
              <el-option v-for="item in scopes" :key="item.management_scope_uid" :label="`${item.canal_name} · ${item.organization_name} · ${rangeText(item)}`" :value="item.management_scope_uid" />
            </el-select>
          </div>
          <div>
            <label>调查表</label>
            <el-select v-model="selector.form_code" filterable placeholder="选择工程类型" :disabled="Boolean(editingUid)" @change="onFormChange">
              <el-option v-for="item in availableDefinitions" :key="item.form_code" :label="`附表${item.form_number} ${item.form_name}`" :value="item.form_code" />
            </el-select>
          </div>
        </div>
      </el-card>

      <el-alert v-if="activeTasks.length === 0" class="entry-review-alert" type="info" :closable="false" show-icon>
        <template #title>
          尚无可用于录入的调查任务，请先到
          <router-link to="/tasks" @click="drawerVisible = false">调查任务中心</router-link>
          新建并下发任务。
        </template>
      </el-alert>

      <el-empty v-if="!selectedDefinition" :description="activeTasks.length ? '请先选择调查任务、调查范围和调查表' : '建立调查任务后，即可在这里开始在线录入'" />

      <template v-else>
        <el-form-item label="调查对象">
          <el-select v-model="assetUid" filterable remote :clearable="!taskDetail?.engineering_asset_uids"
            :remote-method="loadAssets" placeholder="留空登记新工程，或搜索已有工程名称/编号" @change="chooseAsset">
            <el-option v-for="asset in assetOptions" :key="asset.engineering_asset_uid"
              :label="`${asset.asset_name ?? '未命名工程'} · ${asset.business_code ?? ''}`" :value="asset.engineering_asset_uid" />
          </el-select>
        </el-form-item>
        <el-alert v-if="selectedEntry?.duplicate_candidates?.length && !assetUid" type="warning" :closable="false"
          title="发现同名工程，可在上方搜索并复用原档案。" />
        <el-alert v-if="selectedEntry?.status === 'rejected'" class="entry-review-alert" :title="`审核意见：${selectedEntry.review_notes || '请补充完善后重新提交'}`" type="warning" :closable="false" show-icon />

        <section v-for="section in selectedDefinition.sections" :key="section.title" class="entry-form-section">
          <h3>{{ section.title }}</h3>
          <div class="entry-field-grid">
            <div v-for="row in section.rows" :key="row.field_keys.join('-')" class="entry-field-row" :class="{ wide: row.field_keys.length > 1 }">
              <template v-for="(key, index) in row.field_keys" :key="key">
                <div v-if="fieldOf(key)" class="entry-field">
                  <label>{{ fieldOf(key)?.display_label }} <i v-if="fieldOf(key)?.required">*</i></label>
                  <el-select v-if="fieldOf(key)?.input_type === 'choice'" v-model="formData[key]" clearable :placeholder="fieldOf(key)?.placeholder || '请选择'">
                    <el-option v-for="choice in fieldOf(key)?.choices" :key="choice" :label="choice" :value="choice" />
                  </el-select>
                  <el-date-picker v-else-if="fieldOf(key)?.input_type === 'month'" v-model="formData[key]" type="month" value-format="YYYY-MM" format="YYYY年MM月" placeholder="选择月份" />
                  <el-input-number v-else-if="['decimal', 'signed_decimal', 'integer'].includes(fieldOf(key)?.input_type || '')" v-model="formData[key]" :precision="fieldOf(key)?.input_type === 'integer' ? 0 : 3" :max="fieldOf(key)?.maximum ?? undefined" controls-position="right" />
                  <el-input v-else v-model="formData[key]" :disabled="!!assetUid && key === selectedDefinition.asset_name_field" clearable :placeholder="fieldOf(key)?.placeholder || '请输入'" />
                </div>
                <span v-if="index < row.field_keys.length - 1" class="field-separator">{{ row.separator || "—" }}</span>
              </template>
            </div>
          </div>
        </section>

        <section class="entry-form-section evaluation-section">
          <h3>{{ selectedDefinition.evaluation_title }}</h3>
          <p v-if="selectedDefinition.evaluation_note" class="section-note">{{ selectedDefinition.evaluation_note }}</p>
          <el-table :data="evaluations" border>
            <el-table-column prop="category" label="类别" min-width="110" />
            <el-table-column prop="item_name" label="检查项目" min-width="150" />
            <el-table-column label="评价" min-width="260">
              <template #default="{ row }">
                <el-radio-group v-model="row.grade" size="small">
                  <el-radio-button v-for="grade in selectedDefinition.grade_options" :key="grade" :value="grade">{{ grade }}</el-radio-button>
                </el-radio-group>
                <div v-if="selectedStandard(row)" class="grade-standard">{{ selectedStandard(row) }}</div>
              </template>
            </el-table-column>
            <el-table-column label="现场情况说明" min-width="210">
              <template #default="{ row }"><el-input v-model="row.description" placeholder="可填写实测或观察情况" /></template>
            </el-table-column>
            <el-table-column label="备注" min-width="150">
              <template #default="{ row }"><el-input v-model="row.remark" placeholder="选填" /></template>
            </el-table-column>
          </el-table>
        </section>

        <section class="entry-form-section conclusion-section">
          <h3>{{ selectedDefinition.conclusion_title }}</h3>
          <div class="entry-field-grid">
            <div class="entry-field"><label>调查日期 <i>*</i></label><el-date-picker v-model="conclusion.survey_date" type="date" value-format="YYYY-MM-DD" format="YYYY年MM月DD日" /></div>
            <div class="entry-field"><label>总体评价 <i>*</i></label><el-select v-model="conclusion.overall_grade" placeholder="请选择"><el-option v-for="grade in selectedDefinition.grade_options" :key="grade" :label="grade" :value="grade" /></el-select></div>
            <div class="entry-field"><label>调查人员 <i>*</i></label><el-input v-model="conclusion.surveyor_signatures" placeholder="多人可用顿号分隔" /></div>
            <div class="entry-field"><label>水管所负责人</label><el-input v-model="conclusion.water_office_manager_signature" placeholder="选填" /></div>
            <div class="entry-field"><label>工程科负责人</label><el-input v-model="conclusion.engineering_section_chief_signature" placeholder="选填" /></div>
            <div class="entry-field"><label>管理处负责人</label><el-input v-model="conclusion.department_head_signature" placeholder="选填" /></div>
            <div class="entry-field full"><label>调查意见与建议 <i>*</i></label><el-input v-model="conclusion.survey_comment" type="textarea" :rows="3" placeholder="填写现场发现的问题、处置建议或需要说明的情况" /></div>
          </div>
        </section>

        <section class="entry-form-section entry-media-section">
          <div class="entry-media-heading">
            <div>
              <h3>现场照片与视频</h3>
              <p>可上传现场全貌、问题部位和处置前后对比影像；桌面端成果包中的影像也会进入同一正式成果库。</p>
            </div>
            <el-button v-if="editable" :icon="UploadFilled" :loading="uploadingMedia" @click="chooseMedia">添加照片或视频</el-button>
            <input ref="mediaInput" type="file" accept="image/*,video/*" multiple hidden @change="addSelectedMedia" />
          </div>
          <div v-if="uploadingMedia"><span>{{ uploadName }}</span><el-progress :percentage="uploadProgress" /></div>
          <div v-if="selectedEntry?.media.length" class="entry-media-list">
            <div v-for="item in selectedEntry.media" :key="item.media_uid" class="entry-media-item">
              <span class="entry-media-kind">{{ item.media_kind === "photo" ? "照片" : "视频" }}</span>
              <div><strong>{{ item.original_filename }}</strong><small>{{ item.media_role }} · {{ formatSize(item.file_size) }}</small></div>
              <el-button link type="primary" @click="openMedia(item.media_uid)">查看</el-button>
              <el-link :href="onlineMediaUrl(editingUid, item.media_uid, true)" type="primary">下载</el-link>
              <el-button v-if="editable && !uploadingMedia" link type="danger" @click="removeMedia(item.media_uid)">删除</el-button>
            </div>
          </div>
          <el-empty v-else description="尚未添加现场影像（不影响保存草稿）" :image-size="54" />
        </section>
      </template>
    </div>
    <template #footer>
      <div class="entry-drawer-footer">
        <span>草稿不会进入正式成果库，提交并审核通过后才会正式入库。</span>
        <div>
          <el-button @click="drawerVisible = false">关闭</el-button>
          <el-button v-if="selectedDefinition && editable" :loading="saving" @click="saveDraft(true)">保存草稿</el-button>
          <el-button v-if="selectedDefinition && editable" type="primary" :icon="UploadFilled" :loading="saving" @click="saveAndSubmit">提交审核</el-button>
        </div>
      </div>
    </template>
  </el-drawer>

  <el-drawer v-model="detailVisible" title="在线调查记录" size="620px">
    <template v-if="selectedEntry">
      <div class="task-detail-hero">
        <el-tag :type="statusTypes[selectedEntry.status]">{{ statusLabels[selectedEntry.status] }}</el-tag>
        <h2>{{ selectedEntry.asset_name || "尚未填写调查对象名称" }}</h2>
        <p>{{ selectedEntry.form_name }}</p>
      </div>
      <el-descriptions :column="2" border>
        <el-descriptions-item label="所属任务" :span="2">{{ selectedEntry.task_name }}</el-descriptions-item>
        <el-descriptions-item label="项目批次" :span="2">{{ selectedEntry.project_name }} · {{ selectedEntry.batch_name }}</el-descriptions-item>
        <el-descriptions-item label="管理单位">{{ selectedEntry.organization_name }}</el-descriptions-item>
        <el-descriptions-item label="渠道">{{ selectedEntry.canal_name }}</el-descriptions-item>
        <el-descriptions-item label="录入人员">{{ selectedEntry.created_by_username }}</el-descriptions-item>
        <el-descriptions-item label="最近更新">{{ formatTime(selectedEntry.updated_at) }}</el-descriptions-item>
        <el-descriptions-item label="提交人">{{ selectedEntry.submitted_by_username || '—' }}</el-descriptions-item>
        <el-descriptions-item label="最后修改人">{{ selectedEntry.modified_by_username || selectedEntry.created_by_username }}</el-descriptions-item>
        <el-descriptions-item v-if="selectedEntry.review_stage" label="当前审核">{{ reviewStageLabels[selectedEntry.review_stage] }}</el-descriptions-item>
        <el-descriptions-item v-if="selectedEntry.review_notes" label="审核意见" :span="2">{{ selectedEntry.review_notes }}</el-descriptions-item>
      </el-descriptions>
      <el-alert v-if="selectedEntry.status === 'imported'" class="entry-review-alert" title="该记录已审核通过并进入正式成果库，可在“正式成果库”中查询。" type="success" :closable="false" show-icon />
      <div v-for="cycle in selectedEntry.review_history" :key="cycle.revision_no" class="entry-form-section">
        <strong>提交版本 {{ cycle.revision_no }} · {{ cycle.submitted_by_username }}</strong>
        <p v-for="event in cycle.decisions" :key="event.at">{{ reviewStageLabels[event.stage] }} · {{ event.actor_username }} · {{ event.decision === 'accept' ? '通过' : '退回' }} {{ event.notes }}</p>
      </div>
      <h3 class="drawer-section-title">现场照片与视频（{{ selectedEntry.media.length }}）</h3>
      <div v-if="selectedEntry.media.length" class="entry-media-list">
        <div v-for="item in selectedEntry.media" :key="item.media_uid" class="entry-media-item">
          <span class="entry-media-kind">{{ item.media_kind === "photo" ? "照片" : "视频" }}</span>
          <div><strong>{{ item.original_filename }}</strong><small>{{ formatSize(item.file_size) }}</small></div>
          <el-button link type="primary" @click="openEntryMedia(selectedEntry.entry_uid, item.media_uid)">查看</el-button>
        </div>
      </div>
    </template>
  </el-drawer>
</template>
