<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { listEngineeringLedger, type LedgerAsset } from "../api/centralRecords";

const assets = ref<LedgerAsset[]>([]);
const search = ref("");
const loading = ref(false);
const page = ref(1);
const total = ref(0);
const pageSize = 30;

async function refresh() {
  loading.value = true;
  try {
    const result = await listEngineeringLedger({ search: search.value.trim(), limit: pageSize, offset: (page.value - 1) * pageSize });
    assets.value = result.items;
    total.value = result.total;
  } catch {
    ElMessage.error("工程台账加载失败");
  } finally {
    loading.value = false;
  }
}

function applySearch() {
  page.value = 1;
  void refresh();
}

onMounted(refresh);
</script>

<template>
  <div class="module-header">
    <div><h1>工程台账</h1><p>查询正式工程档案及历批次调查记录。</p></div>
  </div>
  <el-card shadow="never" class="business-card">
    <el-input v-model="search" clearable placeholder="搜索工程名称或业务编号" aria-label="搜索工程"
      style="max-width: 340px; margin-bottom: 16px" @keyup.enter="applySearch" @clear="applySearch">
      <template #append><el-button @click="applySearch">查询</el-button></template>
    </el-input>
    <el-table v-loading="loading" :data="assets" empty-text="暂无符合条件的正式工程">
      <el-table-column prop="asset_name" label="工程名称" min-width="200" />
      <el-table-column prop="business_code" label="业务编号" min-width="160" />
      <el-table-column prop="project_name" label="项目" min-width="150" />
      <el-table-column prop="organization_name" label="管理单位" min-width="140" />
      <el-table-column prop="canal_name" label="渠道" min-width="120" />
      <el-table-column label="调查记录" width="130">
        <template #default="{ row }">
          <router-link :to="{ path: '/central-records', query: { asset: row.engineering_asset_uid } }">
            查看 {{ row.record_count }} 条
          </router-link>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-if="total > pageSize" v-model:current-page="page" :page-size="pageSize" :total="total"
      layout="total, prev, pager, next" class="entry-pagination" @current-change="refresh" />
  </el-card>
</template>
