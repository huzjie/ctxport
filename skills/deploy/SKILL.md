---
name: deploy
description: 把服务部署到测试环境；包含镜像构建、k8s 滚动更新与回滚。
triggers: [部署, deploy, 上线]
keywords: [k8s, helm, rollout]
priority: 80
dependencies: [test-run]
provides: [k8s_rollout]
---

# 部署流程

## 步骤

1. 构建镜像并打 tag
2. 推送到 registry
3. helm upgrade --install

## 注意

回滚必须先确认上一个 revision 可用。
