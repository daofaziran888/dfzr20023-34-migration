import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'
import JobTimelineView from '@/views/JobTimelineView.vue'
import DagGraphView from '@/views/DagGraphView.vue'
import MeasurementView from '@/views/MeasurementView.vue'
import MetricEntryView from '@/views/MetricEntryView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    // 计量迁移对账与新计量录入（固定路径，需排在通配模块路由之前）
    { path: '/measurement', name: 'measurement', component: MeasurementView },
    {
      path: '/feed_purchase/metric',
      name: 'feed_purchase_metric',
      component: MetricEntryView,
      props: { moduleKey: 'feed_purchase' },
    },
    {
      path: '/feed_log/metric',
      name: 'feed_log_metric',
      component: MetricEntryView,
      props: { moduleKey: 'feed_log' },
    },
    // 特殊视图：job-timeline
    { path: '/harvest', name: 'harvest', component: JobTimelineView, props: { moduleKey: 'harvest' } },
    { path: '/disease_ctrl', name: 'disease_ctrl', component: JobTimelineView, props: { moduleKey: 'disease_ctrl' } },
    // 特殊视图：dag-graph
    { path: '/trace_link', name: 'trace_link', component: DagGraphView, props: { moduleKey: 'trace_link' } },
    // 通用 CRUD 表格
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router