<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { api } from "../api/http";
import { useRoute } from "vue-router";
import { getOnlineFormDefinitions, type OnlineFormDefinition } from "../api/onlineEntries";
import { Coin, Download, Plus, Refresh, Search, UploadFilled, View } from "@element-plus/icons-vue";
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from "element-plus";

import { getMasterDataSnapshot, type MasterDataSnapshot } from "../api/masterData";
import { listProjects, listSurveyBatches, type Project, type SurveyBatch } from "../api/projects";
import {
  transitionSurveyTask,
  previewTaskAssets,
  type EngineeringAsset,
  updateTaskAssignee,
  type TaskAction,
  createSurveyTask,
  downloadSurveyTask,
  getSurveyTask,
  handoverDesktopDatabase,
  importExistingSurveyTask,
  listSurveyTasks,
  type SurveyTask,
  type SurveyTaskDetail,
  type SurveyTaskSummary,
  type DesktopDatabaseHandoverReport,
  type TaskTargetType,
} from "../api/surveyTasks";
import { useAuthStore } from "../stores/auth";

const auth = useAuthStore();
const route = useRoute();
const parentTask = ref<SurveyTaskDetail | null>(null);
const assignExisting = ref(false);
const taskAssets = ref<EngineeringAsset[]>([]);
const assignedAssets = ref<string[]>([]);
const definitions = ref<OnlineFormDefinition[]>([]);
const loading = ref(false);
const submitting = ref(false);
const dialogVisible = ref(false);
const detailVisible = ref(false);
const formRef = ref<FormInstance>();
const projects = ref<Project[]>([]);
const batches = ref<SurveyBatch[]>([]);
const filterBatches = ref<SurveyBatch[]>([]);
const master = ref<MasterDataSnapshot | null>(null);
const tasks = ref<SurveyTask[]>([]);
const detail = ref<SurveyTaskDetail | null>(null);
const importInput = ref<HTMLInputElement>();
const importing = ref(false);
const databaseInput = ref<HTMLInputElement>();
const databaseImporting = ref(false);
const handoverReport = ref<DesktopDatabaseHandoverReport | null>(null);
const reportVisible = ref(false);
const taskTotal = ref(0);
const currentPage = ref(1);
const pageSize = ref(20);
const taskSummary = ref<SurveyTaskSummary>({
  total: 0,
  draft: 0,
  in_progress: 0,
  pending_close: 0,
  issued: 0,
  downloaded: 0,
  result_received: 0,
  closed: 0,
  cancelled: 0,
});
const filters = reactive({
  keyword: "",
  project_uid: typeof route.query.project === "string" ? route.query.project : "",
  survey_batch_uid: "",
  status: "",
  source_channel: "" as "" | "web_center" | "desktop_handover",
});

const form = reactive({
  project_uid: "",
  survey_batch_uid: "",
  task_name: "",
  notes: "",
  target_unit_type: "department" as TaskTargetType,
  target_master_key: "",
  selected_management_scope_uids: [] as string[],
  assignee_username: "",
  form_codes: [] as string[],
});

const rules: FormRules = {
  project_uid: [{ required: true, message: "请选择项目", trigger: "change" }],
  survey_batch_uid: [{ required: true, message: "请选择进行中批次", trigger: "change" }],
  task_name: [{ required: true, message: "请输入任务名称", trigger: "blur" }],
  target_master_key: [{ required: true, message: "请选择任务目标单位", trigger: "change" }],
  selected_management_scope_uids: [{ type: "array", required: true, min: 1, message: "至少选择一个分管范围", trigger: "change" }],
};

const canWrite = computed(() => auth.hasPermission("tasks.write") && (auth.user?.role !== "participant" ||
  auth.user?.business_roles?.some((role) => ["center", "team_lead", "team_member"].includes(role))));
const managed = computed(() => projects.value.find((item) => item.project_uid === form.project_uid)?.managed ?? false);
const allowedForms = computed(() => definitions.value.filter((item) => !parentTask.value || parentTask.value.form_codes.includes(item.form_code)));
const canDownload = computed(() => auth.hasPermission("tasks.download"));
const hasTaskFilters = computed(() => Object.values(filters).some((value) => Boolean(value)));
const activeProjects = computed(() => projects.value.filter((item) => item.status === "active"));
const activeBatches = computed(() => batches.value.filter((item) => item.status === "active"));
const targetOptions = computed(() => {
  if (!master.value) return [];
  const items = form.target_unit_type === "department" ? master.value.departments : master.value.offices;
  const parent = parentTask.value;
  return items.filter((item) => item.status === "active" && (!parent ||
    parent.frozen_scopes.some((scope) => scope.organization_unit_uid === item.stable_uid)));
});
const eligibleScopes = computed(() => {
  if (!master.value || !form.target_master_key) return [];
  if (parentTask.value) {
    const office = master.value.offices.find((item) => item.master_key === form.target_master_key);
    return parentTask.value.frozen_scopes.filter((item) => item.organization_unit_uid === office?.stable_uid)
      .map((item) => ({ ...item, stable_uid: item.management_scope_uid }));
  }
  if (form.target_unit_type === "water_office") {
    return master.value.management_scopes.filter(
      (item) => item.status === "active" && item.organization_master_key === form.target_master_key,
    );
  }
  const officeKeys = new Set(
    master.value.offices
      .filter((item) => item.parent_master_key === form.target_master_key)
      .map((item) => item.master_key),
  );
  return master.value.management_scopes.filter((item) => item.status === "active" && officeKeys.has(item.organization_master_key));
});

const statusLabels: Record<string, string> = {
  draft: "待下发",
  issued: "待办理",
  downloaded: "已下载",
  in_progress: "办理中",
  result_received: "已有成果返回",
  pending_close: "待办结确认",
  closed: "已办结",
  cancelled: "已取消",
};
const statusTypes: Record<string, "success" | "warning" | "info" | "danger"> = {
  draft: "info",
  in_progress: "success",
  pending_close: "warning",
  issued: "warning",
  downloaded: "warning",
  result_received: "success",
  closed: "info",
  cancelled: "danger",
};

const actionLabels: Record<TaskAction, string> = {
  issue: "下发", start: "开始办理", request_close: "申请办结", return: "退回办理", close: "确认办结", cancel: "取消",
};

function rangeText(item: MasterDataSnapshot["management_scopes"][number] | SurveyTaskDetail["frozen_scopes"][number]) {
  if (item.range_mode === "whole") return "全段";
  if (item.range_mode === "segment_unknown") return "分段（桩号待定）";
  return `${item.start_stake_text ?? "-"} — ${item.end_stake_text ?? "-"}`;
}

function formatTime(value: string | null) {
  return value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
}

function formatSize(value: number) {
  return value < 1024 * 1024 ? `${(value / 1024).toFixed(1)} KB` : `${(value / 1024 / 1024).toFixed(1)} MB`;
}

async function loadTasks() {
  const taskData = await listSurveyTasks({
    keyword: filters.keyword.trim() || undefined,
    project_uid: filters.project_uid || undefined,
    survey_batch_uid: filters.survey_batch_uid || undefined,
    status: filters.status || undefined,
    source_channel: filters.source_channel || undefined,
    limit: pageSize.value,
    offset: (currentPage.value - 1) * pageSize.value,
  });
  tasks.value = taskData.items;
  taskTotal.value = taskData.total;
  taskSummary.value = taskData.summary;
}

async function loadAll() {
  loading.value = true;
  try {
    const [projectData, masterData, forms] = await Promise.all([
      listProjects(),
      getMasterDataSnapshot(),
      getOnlineFormDefinitions(),
    ]);
    definitions.value = forms;
    if (filters.project_uid) filterBatches.value = await listSurveyBatches(filters.project_uid);
    projects.value = projectData;
    master.value = masterData;
    await loadTasks();
  } catch {
    ElMessage.error("任务中心数据加载失败");
  } finally {
    loading.value = false;
  }
}

async function refreshTasks() {
  loading.value = true;
  try {
    await loadTasks();
  } catch {
    ElMessage.error("任务台账加载失败，请稍后重试");
  } finally {
    loading.value = false;
  }
}

async function onProjectChange() {
  form.survey_batch_uid = "";
  form.target_master_key = "";
  form.target_unit_type = parentTask.value ? "water_office" : "department";
  batches.value = form.project_uid ? await listSurveyBatches(form.project_uid) : [];
  if (activeBatches.value.length === 1) form.survey_batch_uid = activeBatches.value[0].survey_batch_uid;
}

async function onFilterProjectChange() {
  filters.survey_batch_uid = "";
  filterBatches.value = filters.project_uid
    ? await listSurveyBatches(filters.project_uid)
    : [];
  currentPage.value = 1;
  await refreshTasks();
}

async function applyFilters() {
  currentPage.value = 1;
  await refreshTasks();
}

async function clearFilters() {
  Object.assign(filters, {
    keyword: "",
    project_uid: "",
    survey_batch_uid: "",
    status: "",
    source_channel: "",
  });
  filterBatches.value = [];
  currentPage.value = 1;
  await refreshTasks();
}

async function changePage(page: number) {
  currentPage.value = page;
  await refreshTasks();
}

async function changePageSize(size: number) {
  pageSize.value = size;
  currentPage.value = 1;
  await refreshTasks();
}

watch(
  () => [form.target_unit_type, form.target_master_key],
  () => {
    form.selected_management_scope_uids = eligibleScopes.value.map((item) => item.stable_uid);
    assignedAssets.value = [];
    taskAssets.value = [];
  },
);

async function openCreate() {
  parentTask.value = null;
  resetForm();
  form.project_uid = filters.project_uid;
  await onProjectChange();
  dialogVisible.value = true;
}

watch(() => [form.selected_management_scope_uids, form.form_codes], () => {
  assignedAssets.value = [];
  taskAssets.value = [];
}, { deep: true });

function resetForm() {
  assignExisting.value = Boolean(parentTask.value?.engineering_asset_uids);
  assignedAssets.value = [];
  taskAssets.value = [];
  Object.assign(form, {
    project_uid: "",
    survey_batch_uid: "",
    task_name: "",
    notes: "",
    target_unit_type: "department",
    target_master_key: "",
    selected_management_scope_uids: [],
    assignee_username: "",
    form_codes: [],
  });
  batches.value = [];
}

async function openChild(task: SurveyTask) {
  try {
    parentTask.value = await getSurveyTask(task.task_uid);
    resetForm();
    form.project_uid = task.project_uid;
    await onProjectChange();
    form.survey_batch_uid = task.survey_batch_uid;
    detailVisible.value = false;
    dialogVisible.value = true;
  } catch (error) { showError(error); }
}

function showError(error: unknown) {
  const message = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
  ElMessage.error(typeof message === "string" ? message : "任务操作失败，请核对条件后重试。");
}

async function findTaskAssets(search = "") {
  if (!form.project_uid || !form.survey_batch_uid || !form.target_master_key || !form.selected_management_scope_uids.length) {
    taskAssets.value = [];
    return;
  }
  try {
    taskAssets.value = await previewTaskAssets({
      ...form, task_name: form.task_name.trim() || "查询可分派工程",
      parent_task_uid: parentTask.value?.task_uid, form_codes: form.form_codes.length ? form.form_codes : null,
    }, search);
  } catch (error) { showError(error); }
}

async function submit(draft = false) {
  if (!(await formRef.value?.validate())) return;
  if (assignExisting.value && !assignedAssets.value.length) { ElMessage.warning("请选择要分派的已有工程"); return; }
  submitting.value = true;
  try {
    await createSurveyTask({ ...form, notes: form.notes || null, draft,
      parent_task_uid: parentTask.value?.task_uid,
      assignee_username: form.assignee_username.trim() || null,
      form_codes: form.form_codes.length ? form.form_codes : null,
      engineering_asset_uids: assignExisting.value ? assignedAssets.value : null,
    });
    dialogVisible.value = false;
    ElMessage.success(draft ? "任务草稿已保存" : "任务已下发");
    await loadAll();
  } catch (error) {
    showError(error);
  } finally {
    submitting.value = false;
  }
}

async function doDownload(task: SurveyTask) {
  try {
    await downloadSurveyTask(task);
    ElMessage.success("任务文件已下载，可在桌面端“任务接收”中导入");
    await loadAll();
  } catch {
    ElMessage.error("任务文件下载失败，请稍后重试");
  }
}

function chooseExistingTasks() {
  importInput.value?.click();
}

async function importExistingTasks(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (!files.length) return;
  const invalid = files.find((file) => !file.name.toLowerCase().endsWith(".ydtask"));
  if (invalid) {
    ElMessage.error("请选择桌面端原始调查任务文件（.ydtask）");
    return;
  }
  importing.value = true;
  let success = 0;
  let failed = 0;
  for (const file of files) {
    try {
      await importExistingSurveyTask(file);
      success += 1;
    } catch (error: any) {
      failed += 1;
      const detail = String(error?.response?.data?.detail || "任务文件无法登记");
      ElMessage.error(`${file.name}：${detail}`);
    }
  }
  importing.value = false;
  if (success) ElMessage.success(`已接续 ${success} 个桌面端既有任务${failed ? `，${failed} 个需要核对` : ""}`);
  await loadAll();
}

async function chooseDesktopDatabase() {
  try {
    await ElMessageBox.confirm(
      "请使用桌面端中心数据库的完整备份。系统只读取已经正式下发的任务历史，不读取未下发草稿，不修改所选数据库，也不会覆盖 Web 中已有任务。建议先退出桌面端再复制数据库文件，避免备份不完整。",
      "从桌面中心库接续任务",
      {
        confirmButtonText: "选择数据库备份",
        cancelButtonText: "暂不处理",
        type: "info",
        distinguishCancelAndClose: true,
      },
    );
    databaseInput.value?.click();
  } catch {
    // 用户取消，不提示错误。
  }
}

async function importDesktopDatabase(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  if (!/[.](db|sqlite|sqlite3)$/i.test(file.name)) {
    ElMessage.error("请选择桌面端数据库备份（.db、.sqlite 或 .sqlite3）");
    return;
  }
  databaseImporting.value = true;
  try {
    handoverReport.value = await handoverDesktopDatabase(file);
    reportVisible.value = true;
    const report = handoverReport.value;
    if (report.conflict_tasks) {
      ElMessage.warning(`接续完成：新增 ${report.imported_tasks} 个，已有 ${report.existing_tasks} 个，${report.conflict_tasks} 个需要核对`);
    } else {
      ElMessage.success(`接续完成：新增 ${report.imported_tasks} 个，已有 ${report.existing_tasks} 个`);
    }
    await loadAll();
  } catch (error: any) {
    ElMessage.error(String(error?.response?.data?.detail || "数据库备份无法接续，请核对文件后重试"));
  } finally {
    databaseImporting.value = false;
  }
}

async function confirmScope(task: SurveyTaskDetail, scopeUid: string, outcome: "surveyed" | "no_engineering") {
  try {
    const notes = outcome === "no_engineering"
      ? (await ElMessageBox.prompt("请说明调查情况", "确认无相关工程", { inputValidator: (input) => !!input.trim() || "请填写说明" })).value : "";
    await api.put(`/delivery/tasks/${task.task_uid}/coverage/${scopeUid}`, { outcome, notes });
    detail.value = await getSurveyTask(task.task_uid);
    await loadTasks();
    ElMessage.success("范围完成情况已确认");
  } catch (error) {
    if (error !== "cancel" && error !== "close") showError(error);
  }
}

async function correctTask(task: SurveyTaskDetail, reopen: boolean) {
  try {
    const reason = (await ElMessageBox.prompt("填写纠正原因", reopen ? "重新开启任务" : "纠正责任账号")).value;
    if (reopen) await api.post(`/delivery/tasks/${task.task_uid}/reopen`, { reason });
    else {
      const username = (await ElMessageBox.prompt("填写责任账号，留空改为按单位办理", "责任账号")).value;
      await api.put(`/delivery/tasks/${task.task_uid}/responsibility`, { reason, username: username || null });
    }
    detail.value = await getSurveyTask(task.task_uid);
    await loadTasks();
  } catch (error) { if (error !== "cancel" && error !== "close") showError(error); }
}

async function showDetail(task: Pick<SurveyTask, "task_uid">) {
  try {
    detail.value = await getSurveyTask(task.task_uid);
    detailVisible.value = true;
  } catch {
    ElMessage.error("任务详情读取失败，请稍后重试");
  }
}

async function transition(task: SurveyTask, action: TaskAction) {
  try {
    if (action === "cancel" || action === "close") {
      await ElMessageBox.confirm(`确认${actionLabels[action]}任务“${task.task_name}”？`, actionLabels[action], { type: "warning" });
    }
    await transitionSurveyTask(task.task_uid, action);
    detailVisible.value = false;
    ElMessage.success("任务状态已更新");
    await loadAll();
  } catch (error) {
    if (error === "cancel" || error === "close") return;
    showError(error);
  }
}

async function reassign(task: SurveyTaskDetail) {
  try {
    const { value } = await ElMessageBox.prompt("输入目标单位已获授权的办理账号，留空恢复按单位办理。", "调整办理人员", {
      inputValue: task.assignee_username ?? "",
    });
    detail.value = await updateTaskAssignee(task.task_uid, value.trim() || null);
    await loadTasks();
    ElMessage.success("办理人员已更新");
  } catch (error) {
    if (error !== "cancel" && error !== "close") showError(error);
  }
}

onMounted(loadAll);
watch(() => route.query.task_uid, (uid) => { if (typeof uid === "string") void showDetail({ task_uid: uid }); }, { immediate: true });
</script>

<template>
  <div class="module-header">
    <div>
      <div class="eyebrow">调查工作安排</div>
      <h1>调查任务中心</h1>
      <p>{{ canWrite ? "在项目内下发和分派调查任务，跟进各单位办理进度。" : "查看调查任务、负责单位和执行进度。" }}</p>
    </div>
    <div class="header-actions">
      <el-button :icon="Refresh" :loading="loading" @click="refreshTasks">刷新</el-button>
      <el-button v-if="auth.hasPermission('tasks.import_legacy')" :icon="UploadFilled" :loading="importing" @click="chooseExistingTasks">接续已有桌面任务</el-button>
      <el-button v-if="auth.isAdmin" :icon="Coin" :loading="databaseImporting" @click="chooseDesktopDatabase">从桌面中心库接续</el-button>
      <el-button v-if="canWrite" type="primary" :icon="Plus" @click="openCreate">新建并下发任务</el-button>
      <input ref="importInput" type="file" accept=".ydtask" multiple hidden @change="importExistingTasks" />
      <input ref="databaseInput" type="file" accept=".db,.sqlite,.sqlite3" hidden @change="importDesktopDatabase" />
    </div>
  </div>

  <el-alert
    v-if="canWrite"
    class="linkage-alert"
    title="与桌面端联动：中心下发任务文件 → 基层桌面端“任务接收”导入 → 完成现场调查后由桌面端导出成果文件 → 回到成果中心上传。"
    type="success"
    :closable="false"
    show-icon
  />

  <el-alert
    v-if="canWrite"
    class="task-handover-alert"
    title="已经由桌面端下发、仍在执行或需要回收历史成果的任务，不用重建。有原始任务文件时可批量接续；文件不全时，由系统管理员从桌面中心数据库备份接续正式下发历史。"
    type="info"
    :closable="false"
    show-icon
  />

  <div class="task-stat-row">
    <div><span>任务总数</span><strong>{{ taskSummary.total }}</strong></div>
    <div><span>待办理 / 办理中</span><strong>{{ taskSummary.issued + taskSummary.downloaded + taskSummary.in_progress + taskSummary.result_received }}</strong></div>
    <div><span>待办结确认</span><strong>{{ taskSummary.pending_close }}</strong></div>
    <div><span>已办结</span><strong>{{ taskSummary.closed }}</strong></div>
  </div>

  <el-card shadow="never" class="business-card task-list-card" v-loading="loading">
    <template #header>
      <div class="task-ledger-header">
        <div>
          <strong>任务协同台账</strong>
          <span>共 {{ taskTotal }} 条符合当前条件</span>
        </div>
        <div class="task-filter-row">
          <el-input
            v-model="filters.keyword"
            clearable
            placeholder="任务、单位、项目或批次"
            style="width: 230px"
            @keyup.enter="applyFilters"
            @clear="applyFilters"
          />
          <el-select v-model="filters.project_uid" clearable placeholder="全部项目" style="width: 180px" @change="onFilterProjectChange">
            <el-option v-for="item in projects" :key="item.project_uid" :label="item.name" :value="item.project_uid" />
          </el-select>
          <el-select v-model="filters.survey_batch_uid" clearable placeholder="全部批次" style="width: 170px" :disabled="!filters.project_uid" @change="applyFilters">
            <el-option v-for="item in filterBatches" :key="item.survey_batch_uid" :label="item.batch_name" :value="item.survey_batch_uid" />
          </el-select>
          <el-select v-model="filters.source_channel" clearable placeholder="全部来源" style="width: 140px" @change="applyFilters">
            <el-option label="Web 下发" value="web_center" />
            <el-option label="桌面端接续" value="desktop_handover" />
          </el-select>
          <el-select v-model="filters.status" clearable placeholder="全部进度" style="width: 150px" @change="applyFilters">
            <el-option v-for="(label, value) in statusLabels" :key="value" :label="label" :value="value" />
          </el-select>
          <el-button type="primary" :icon="Search" @click="applyFilters">查询</el-button>
          <el-button v-if="hasTaskFilters" @click="clearFilters">清空</el-button>
        </div>
      </div>
    </template>
    <el-table :data="tasks" stripe height="520">
      <el-table-column prop="task_name" label="任务" min-width="210">
        <template #default="scope">
          <div class="task-name">{{ scope.row.task_name }}</div>
          <div class="result-secondary">{{ scope.row.project_name }} · {{ scope.row.batch_name }}</div>
        </template>
      </el-table-column>
      <el-table-column label="目标单位" min-width="180">
        <template #default="scope">
          <div>{{ scope.row.organization_name }}</div>
          <div class="result-secondary">{{ scope.row.target_unit_type === 'department' ? '交由管理处分派到所属水管所' : '直接交由水管所调查' }}</div>
        </template>
      </el-table-column>
      <el-table-column label="任务来源" width="120">
        <template #default="scope">
          <el-tag :type="scope.row.source_channel === 'desktop_handover' ? 'warning' : 'info'" effect="plain">
            {{ scope.row.source_channel === "desktop_handover" ? "桌面端接续" : "Web下发" }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="selected_scope_count" label="分管范围" width="100" align="center" />
      <el-table-column prop="form_count" label="调查表" width="85" align="center" />
      <el-table-column label="状态" width="120">
        <template #default="scope"><el-tag :type="statusTypes[scope.row.status]" effect="light">{{ statusLabels[scope.row.status] || "状态待确认" }}</el-tag></template>
      </el-table-column>
      <el-table-column label="创建时间" width="170">
        <template #default="scope">{{ formatTime(scope.row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="250" fixed="right">
        <template #default="scope">
          <el-button link :icon="View" @click="showDetail(scope.row)">详情</el-button>
          <el-button v-if="canDownload && !['draft', 'cancelled'].includes(scope.row.status)" link type="primary" :icon="Download" @click="doDownload(scope.row)">下载</el-button>
          <el-button v-if="scope.row.can_handle && ['issued','downloaded','in_progress','result_received'].includes(scope.row.status)" link type="primary"
            @click="$router.push({ path: '/online-entry', query: { task: scope.row.task_uid, new: '1' } })">录入调查</el-button>
          <el-button v-if="scope.row.can_split" link type="primary" @click="openChild(scope.row)">分派子任务</el-button>
          <el-button v-for="action in scope.row.actions as TaskAction[]" :key="action" link :type="action === 'cancel' ? 'danger' : 'primary'" @click="transition(scope.row, action)">{{ actionLabels[action] }}</el-button>
        </template>
      </el-table-column>
      <template #empty>
        <div class="business-empty">
          <div class="business-empty-mark">任</div>
          <h3>{{ hasTaskFilters ? "没有符合条件的任务" : "还没有下发调查任务" }}</h3>
          <p>{{ hasTaskFilters ? "可以调整上方查询条件，查看其他项目、批次或办理进度。" : "先确认项目批次已进入“进行中”，并在单位与渠系中设置好调查范围，再把任务交给桌面端或用于 Web 在线录入。" }}</p>
          <div class="empty-actions">
            <el-button v-if="canWrite" type="primary" :icon="Plus" @click="openCreate">新建调查任务</el-button>
            <el-button @click="$router.push('/projects')">检查项目批次</el-button>
            <el-button @click="$router.push('/master-data')">检查单位与渠系</el-button>
          </div>
        </div>
      </template>
    </el-table>
    <div class="task-pagination">
      <el-pagination
        v-model:current-page="currentPage"
        v-model:page-size="pageSize"
        :page-sizes="[20, 50, 100]"
        :total="taskTotal"
        layout="total, sizes, prev, pager, next, jumper"
        background
        @current-change="changePage"
        @size-change="changePageSize"
      />
    </div>
  </el-card>

  <el-dialog v-model="dialogVisible"  :title="parentTask ? '分派子任务' : '新建调查任务'" width="760px" destroy-on-close>
    <el-alert title="任务生成后，本次调查的单位、渠道和范围将固定保存，后续基础资料调整不会影响已经开展的调查。" type="info" :closable="false" show-icon />
    <el-alert v-if="!activeProjects.length" class="task-readiness-alert" type="warning" :closable="false" show-icon>
      <template #title>目前没有启用的调查项目，请先到 <router-link to="/projects" @click="dialogVisible = false">项目批次</router-link> 建立项目。</template>
    </el-alert>
    <el-alert v-else-if="master && !master.management_scopes.some((item) => item.status === 'active')" class="task-readiness-alert" type="warning" :closable="false" show-icon>
      <template #title>目前没有可下发的分管范围，请先到 <router-link to="/master-data" @click="dialogVisible = false">单位与渠系</router-link> 设置渠道分管所。</template>
    </el-alert>
    <el-form ref="formRef" :model="form" :rules="rules" label-position="top" class="task-create-form">
      <div class="two-column-form">
        <el-form-item label="项目" prop="project_uid">
          <el-select v-model="form.project_uid" placeholder="选择启用项目" :disabled="!!parentTask" filterable @change="onProjectChange">
            <el-option v-for="item in activeProjects" :key="item.project_uid" :label="item.name" :value="item.project_uid" />
          </el-select>
        </el-form-item>
        <el-form-item label="进行中调查批次" prop="survey_batch_uid">
          <el-select v-model="form.survey_batch_uid" placeholder="先选择项目" :disabled="!!parentTask" filterable>
            <el-option v-for="item in activeBatches" :key="item.survey_batch_uid" :label="`${item.batch_name}（${item.batch_code}）`" :value="item.survey_batch_uid" />
          </el-select>
          <div v-if="form.project_uid && !activeBatches.length" class="form-guidance warning">所选项目暂无“进行中”的调查批次，请先到项目批次页面调整。</div>
        </el-form-item>
        <el-form-item label="任务名称" prop="task_name">
          <el-input v-model="form.task_name" placeholder="例如：2026年度总干渠处现状调查" maxlength="240" />
        </el-form-item>
        <el-form-item v-if="!managed && !parentTask" label="下发方式" prop="target_unit_type">
          <el-segmented v-model="form.target_unit_type" :options="[{ label: '整个管理处', value: 'department' }, { label: '指定水管所', value: 'water_office' }]" />
        </el-form-item>
      </div>
      <el-form-item label="任务目标单位" prop="target_master_key">
        <el-select v-model="form.target_master_key" placeholder="请选择" filterable>
          <el-option v-for="item in targetOptions" :key="item.master_key" :label="item.name" :value="item.master_key" />
        </el-select>
      </el-form-item>
      <el-form-item label="本次调查范围" prop="selected_management_scope_uids">
        <div class="scope-picker">
          <div class="scope-picker-toolbar">
            <span>已选择 {{ form.selected_management_scope_uids.length }} / {{ eligibleScopes.length }} 项</span>
            <el-button link type="primary" @click="form.selected_management_scope_uids = eligibleScopes.map((item) => item.stable_uid)">全选</el-button>
            <el-button link @click="form.selected_management_scope_uids = []">清空</el-button>
          </div>
          <el-checkbox-group v-model="form.selected_management_scope_uids">
            <div v-for="item in eligibleScopes" :key="item.stable_uid" class="scope-option">
              <el-checkbox :value="item.stable_uid">
                <strong>{{ item.canal_name }}</strong>
                <span>{{ item.organization_name }} · {{ rangeText(item) }}</span>
              </el-checkbox>
            </div>
          </el-checkbox-group>
          <el-empty v-if="form.target_master_key && !eligibleScopes.length" description="该单位暂无已确认的正式分管范围" :image-size="60" />
        </div>
      </el-form-item>
      <el-form-item label="工程类型（留空沿用全部可用类型）">
        <el-select v-model="form.form_codes" multiple filterable collapse-tags>
          <el-option v-for="item in allowedForms" :key="item.form_code" :label="item.form_name" :value="item.form_code" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="managed" label="调查对象">
        <el-checkbox v-model="assignExisting" :disabled="!!parentTask?.engineering_asset_uids"
          @change="assignExisting ? findTaskAssets() : assignedAssets = []">分派已有工程</el-checkbox>
        <el-select v-if="assignExisting" v-model="assignedAssets" multiple filterable remote collapse-tags
          :remote-method="findTaskAssets" @visible-change="(open: boolean) => open && findTaskAssets()"
          placeholder="按工程名称或业务编号搜索">
          <el-option v-for="asset in taskAssets" :key="asset.engineering_asset_uid"
            :label="`${asset.asset_name || '未命名工程'} · ${asset.business_code || ''}`" :value="asset.engineering_asset_uid" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="managed" label="指定办理账号（选填）">
        <el-input v-model="form.assignee_username" placeholder="默认交由目标单位办理" maxlength="80" />
      </el-form-item>
      <el-form-item label="任务说明（选填）">
        <el-input v-model="form.notes" type="textarea" :rows="3" maxlength="2000" show-word-limit />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="dialogVisible = false">取消</el-button>
      <el-button v-if="managed" :loading="submitting" @click="submit(true)">保存草稿</el-button>
      <el-button type="primary" :loading="submitting" @click="submit(false)">下发任务</el-button>
    </template>
  </el-dialog>

  <el-drawer v-model="detailVisible" title="调查任务详情" size="620px">
    <template v-if="detail">
      <div class="task-detail-hero">
        <el-tag :type="statusTypes[detail.status]">{{ statusLabels[detail.status] || "状态待确认" }}</el-tag>
        <h2>{{ detail.task_name }}</h2>
        <p>{{ detail.project_name }} · {{ detail.batch_name }}</p>
      </div>
      <el-descriptions :column="2" border>
        <el-descriptions-item label="目标单位">{{ detail.organization_name }}</el-descriptions-item>
        <el-descriptions-item v-if="detail.managed" label="指定办理人员">
          {{ detail.assignee_username || "按单位办理" }}
          <el-button v-if="detail.can_reassign" link type="primary" @click="reassign(detail)">调整</el-button>
        </el-descriptions-item>
        <el-descriptions-item label="下发方式">{{ detail.target_unit_type === 'department' ? '管理处统一接收并分派' : '水管所直接接收' }}</el-descriptions-item>
        <el-descriptions-item label="分管范围">{{ detail.selected_scope_count }} 项</el-descriptions-item>
        <el-descriptions-item label="调查表">{{ detail.form_count }} 张</el-descriptions-item>
        <el-descriptions-item label="下载次数">{{ detail.download_count }}</el-descriptions-item>
        <el-descriptions-item label="文件大小">{{ formatSize(detail.file_size) }}</el-descriptions-item>
        <el-descriptions-item label="调查依据" :span="2">任务下发时的正式组织、渠道和分管范围</el-descriptions-item>
        <el-descriptions-item label="创建人员">{{ detail.created_by_username }}</el-descriptions-item>
        <el-descriptions-item label="创建时间">{{ formatTime(detail.created_at) }}</el-descriptions-item>
        <el-descriptions-item label="任务来源" :span="2">
          {{ detail.source_channel === "desktop_handover" ? `既有桌面任务接续${detail.source_filename ? ` · ${detail.source_filename}` : ""}` : "由 Web 中心统一下发" }}
        </el-descriptions-item>
      </el-descriptions>
      <el-button v-if="auth.isAdmin && detail.status === 'closed'" @click="correctTask(detail, true)">重开任务</el-button>
      <el-button v-if="auth.isAdmin && detail.managed && !['closed','cancelled'].includes(detail.status)" @click="correctTask(detail, false)">纠正责任账号</el-button>
      <h3 class="drawer-section-title">本次确定的调查范围</h3>
      <div v-for="item in detail.frozen_scopes" :key="item.management_scope_uid" class="frozen-scope-row">
        <div><strong>{{ item.canal_name }}</strong><span>{{ item.organization_name }}</span></div>
        <div>
          <el-tag effect="plain">{{ rangeText(item) }}</el-tag>
          <el-tag v-if="detail.coverage[item.management_scope_uid]" type="success">
            {{ detail.coverage[item.management_scope_uid].outcome === 'surveyed' ? '已确认完成' : '已调查无工程' }}
          </el-tag>
          <template v-if="detail.can_confirm_scope">
            <el-button link type="primary" @click="confirmScope(detail, item.management_scope_uid, 'surveyed')">确认完成</el-button>
            <el-button link @click="confirmScope(detail, item.management_scope_uid, 'no_engineering')">确认无工程</el-button>
          </template>
        </div>
      </div>
    </template>
  </el-drawer>

  <el-dialog v-model="reportVisible" title="桌面任务接续结果" width="680px">
    <template v-if="handoverReport">
      <el-alert
        :title="handoverReport.conflict_tasks ? '接续已完成，部分任务需要核对' : '桌面端正式下发任务已接续完成'"
        :type="handoverReport.conflict_tasks ? 'warning' : 'success'"
        :closable="false"
        show-icon
      />
      <div class="handover-report-grid">
        <div><span>发现正式任务</span><strong>{{ handoverReport.discovered_tasks }}</strong></div>
        <div><span>本次新增</span><strong>{{ handoverReport.imported_tasks }}</strong></div>
        <div><span>已经存在</span><strong>{{ handoverReport.existing_tasks }}</strong></div>
        <div><span>需要核对</span><strong>{{ handoverReport.conflict_tasks }}</strong></div>
      </div>
      <el-descriptions :column="2" border>
        <el-descriptions-item label="数据库备份">{{ handoverReport.source_filename }}</el-descriptions-item>
        <el-descriptions-item label="补建资料">{{ handoverReport.created_projects }} 个项目、{{ handoverReport.created_batches }} 个批次</el-descriptions-item>
      </el-descriptions>
      <div v-if="handoverReport.issues.length" class="handover-issues">
        <h3>需要核对的任务</h3>
        <div v-for="item in handoverReport.issues" :key="item" class="handover-issue-row">{{ item }}</div>
      </div>
      <p class="handover-note">这里只登记桌面端已经正式下发的任务，不导入草稿或当前编辑内容。后续上传原成果文件时，系统会继续按原任务身份和原调查范围核验。</p>
    </template>
    <template #footer><el-button type="primary" @click="reportVisible = false">完成</el-button></template>
  </el-dialog>
</template>

<style scoped>
.task-ledger-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  flex-wrap: wrap;
}

.task-ledger-header > div:first-child {
  display: flex;
  align-items: baseline;
  gap: 12px;
}

.task-ledger-header > div:first-child strong {
  font-size: 17px;
}

.task-ledger-header > div:first-child span {
  color: var(--el-text-color-secondary);
  font-size: 14px;
}

.task-filter-row {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  flex: 1;
  flex-wrap: wrap;
}

.task-pagination {
  display: flex;
  justify-content: flex-end;
  padding-top: 18px;
}

.handover-report-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin: 18px 0;
}

.handover-report-grid > div {
  padding: 16px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
  background: var(--el-fill-color-lighter);
}

.handover-report-grid span,
.handover-report-grid strong {
  display: block;
}

.handover-report-grid span {
  color: var(--el-text-color-secondary);
  font-size: 14px;
}

.handover-report-grid strong {
  margin-top: 6px;
  color: var(--el-text-color-primary);
  font-size: 26px;
}

.handover-issues {
  margin-top: 18px;
}

.handover-issues h3 {
  margin: 0 0 10px;
  font-size: 16px;
}

.handover-issue-row {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  color: var(--el-color-warning-dark-2);
  background: var(--el-color-warning-light-9);
  line-height: 1.6;
}

.handover-note {
  margin: 16px 0 0;
  color: var(--el-text-color-secondary);
  line-height: 1.7;
}

@media (max-width: 760px) {
  .task-filter-row {
    justify-content: flex-start;
  }

  .handover-report-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
