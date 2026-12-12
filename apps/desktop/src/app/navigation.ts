import type { ComponentType, SVGProps } from "react";
import type { ImageWorkspaceTab } from "../features/image-pool/imageWorkspaceMode";
import type { ToolTab } from "../types/tools";
import {
  IconBox,
  IconCrop,
  IconCube,
  IconFlow,
  IconGallery,
  IconImages,
  IconInbox,
  IconMask,
  IconMerge,
  IconMotion,
  IconOverview,
  IconPackage,
  IconReview,
  IconSparkle,
  IconTag,
  IconVideo
} from "../ui/icons";

export type NavIcon = ComponentType<SVGProps<SVGSVGElement> & { size?: number }>;

export type NavTarget = { tab: ToolTab; imageTab?: ImageWorkspaceTab };

export type NavItem = {
  id: string;
  label: string;
  icon: NavIcon;
  target: NavTarget;
  keywords: string;
  /** Shows the image-pool "new" count. */
  badge?: "image-pool-new";
};

export type NavGroup = { id: string; label: string | null; items: NavItem[] };

/** Tool groups used to assemble each module sidebar. */
const NAV_GROUPS: NavGroup[] = [
  {
    id: "gallery",
    label: null,
    items: [
      {
        id: "gallery",
        label: "Gallery",
        icon: IconGallery,
        target: { tab: "gallery" },
        keywords: "gallery prompts noobai anima tagger lora export 图库 提示词 反推 训练集"
      }
    ]
  },
  {
    id: "workspace",
    label: "Workspace",
    items: [
      {
        id: "overview",
        label: "Overview",
        icon: IconOverview,
        target: { tab: "library" },
        keywords: "overview workspace versions snapshot library 概览"
      },
      {
        id: "classes",
        label: "Classes",
        icon: IconTag,
        target: { tab: "classes" },
        keywords: "classes taxonomy detect classify rename archive 类别"
      }
    ]
  },
  {
    id: "data",
    label: "Data",
    items: [
      {
        id: "image-pool",
        label: "Image pool",
        icon: IconImages,
        target: { tab: "image-pool", imageTab: "image-pool" },
        keywords: "image pool media import duplicates 图片库",
        badge: "image-pool-new"
      },
      {
        id: "video-capture",
        label: "Video capture",
        icon: IconVideo,
        target: { tab: "video-capture" },
        keywords: "video capture screenshot segments export frames 视频截帧"
      },
      {
        id: "mocap",
        label: "Motion capture",
        icon: IconMotion,
        target: { tab: "mocap" },
        keywords: "mocap motion capture animocap pose skeleton bvh vrma 动捕 动作捕捉"
      }
    ]
  },
  {
    id: "annotate",
    label: "Annotate",
    items: [
      {
        id: "label",
        label: "Label",
        icon: IconBox,
        target: { tab: "label" },
        keywords: "label annotate box video image detection classify 标注"
      },
      {
        id: "auto-label",
        label: "Auto-label",
        icon: IconSparkle,
        target: { tab: "train" },
        keywords: "auto label pt model predict train 自动标注"
      }
    ]
  },
  {
    id: "curate",
    label: "Curate",
    items: [
      {
        id: "dataset-review",
        label: "Dataset review",
        icon: IconReview,
        target: { tab: "image-pool", imageTab: "yolo" },
        keywords: "review dataset filter class flag junk 数据集审阅"
      },
      {
        id: "crop",
        label: "Batch crop",
        icon: IconCrop,
        target: { tab: "crop" },
        keywords: "crop batch smart 批量裁剪"
      },
      {
        id: "mask-noise",
        label: "Mask cleanup",
        icon: IconMask,
        target: { tab: "mask-noise" },
        keywords: "mask noise cleanup blackout 掩码清理"
      }
    ]
  },
  {
    id: "ship",
    label: "Ship",
    items: [
      {
        id: "train-prep",
        label: "Dataset prep",
        icon: IconPackage,
        target: { tab: "train-prep" },
        keywords: "dataset prep split yaml train val export 数据集准备"
      },
      {
        id: "merge",
        label: "Merge",
        icon: IconMerge,
        target: { tab: "merge" },
        keywords: "merge zip dataset combine 数据集合并"
      }
    ]
  },
  {
    id: "automate",
    label: "Automate",
    items: [
      {
        id: "orchestrate",
        label: "Orchestrator",
        icon: IconFlow,
        target: { tab: "orchestrate" },
        keywords: "orchestrate ui map page element automation flow temporal 编排"
      }
    ]
  }
];

/** Reachable from the command palette only. */
const SECONDARY_NAV_ITEMS: NavItem[] = [
  {
    id: "start",
    label: "Start page",
    icon: IconOverview,
    target: { tab: "home" },
    keywords: "home start welcome recent 开始"
  },
  {
    id: "legacy-assign",
    label: "Legacy assign",
    icon: IconInbox,
    target: { tab: "image-pool", imageTab: "inbox" },
    keywords: "inbox assign export dataset 旧版分配"
  }
];

export type WorkbenchModuleId = "gallery" | "models" | "lora" | "yolo" | "mocap";

export type WorkbenchModule = {
  id: WorkbenchModuleId;
  label: string;
  description: string;
  icon: NavIcon;
  landing: NavTarget;
  groups: NavGroup[];
  secondary: NavItem[];
  workspace: boolean;
};

const galleryGroups = NAV_GROUPS.filter((group) => group.id === "gallery");
const loraGallery: NavItem = {
  id: "lora-gallery",
  label: "图集",
  icon: IconImages,
  target: { tab: "lora" },
  keywords: "lora character render caption dataset 角色渲染 训练图集"
};
const mocapGroup: NavGroup = {
  id: "mocap",
  label: null,
  items: NAV_GROUPS.flatMap((group) => group.items).filter(
    (item) => item.id === "mocap" || item.id === "video-capture"
  )
};
export const YOLO_NAV_GROUPS = NAV_GROUPS.filter(
  (group) => group.id !== "gallery" && group.id !== "automate"
).map((group) => ({ ...group, items: group.items.filter((item) => item.id !== "mocap") }));

export const MODULES: WorkbenchModule[] = [
  {
    id: "gallery",
    label: "图库",
    description: "检索图片、解析生成参数、整理提示词",
    icon: IconGallery,
    landing: { tab: "gallery" },
    groups: galleryGroups,
    secondary: [],
    workspace: false
  },
  {
    id: "models",
    label: "模型库",
    description: "浏览 3D 模型、预览与收藏",
    icon: IconCube,
    landing: { tab: "models" },
    groups: [{
      id: "models", label: null,
      items: [{
        id: "model-library", label: "模型库", icon: IconCube, target: { tab: "models" },
        keywords: "3d model library blender blend fbx obj glb pmx vrm 模型 预览 收藏"
      }]
    }],
    secondary: [],
    workspace: false
  },
  {
    id: "lora",
    label: "LoRA",
    description: "角色图集、打标与导出",
    icon: IconSparkle,
    landing: loraGallery.target,
    groups: [{
      id: "lora",
      label: null,
      items: [
        loraGallery,
        { id: "lora-labels", label: "标签", icon: IconTag, target: { tab: "lora-labels" }, keywords: "caption 表情 标签 打标" },
        { id: "lora-train", label: "LoRA 训练", icon: IconSparkle, target: { tab: "lora-train" }, keywords: "LoRA Anima NoobAI 训练 导出" }
      ]
    }],
    secondary: [],
    workspace: false
  },
  {
    id: "yolo",
    label: "YOLO",
    description: "管理素材、标注与复核",
    icon: IconBox,
    landing: { tab: "library" },
    groups: YOLO_NAV_GROUPS,
    secondary: [
      ...SECONDARY_NAV_ITEMS,
      ...NAV_GROUPS.filter((group) => group.id === "automate").flatMap((group) => group.items)
    ],
    workspace: true
  },
  {
    id: "mocap",
    label: "动捕",
    description: "捕捉、修正与导出动作",
    icon: IconMotion,
    landing: { tab: "mocap" },
    groups: [mocapGroup],
    secondary: [],
    workspace: true
  }
];

export function moduleAllowsTab(module: WorkbenchModule, tab: ToolTab) {
  return (
    module.groups.some((group) => group.items.some((item) => item.target.tab === tab)) ||
    module.secondary.some((item) => item.target.tab === tab)
  );
}

/** Store only stable navigation IDs, never workspace paths or asset names. */
export const LAST_TOOL_KEY = "silverbench.lastTool.v1";
export const TOOL_DESTINATIONS = MODULES.flatMap((module) =>
  [...module.groups.flatMap((group) => group.items), ...module.secondary].map((item) => ({
    module,
    item,
    id: `${module.id}/${item.id}`
  }))
);

export function destinationFor(moduleId: WorkbenchModuleId, tab: ToolTab, imageTab: ImageWorkspaceTab) {
  return TOOL_DESTINATIONS.find(({ module, item }) =>
    module.id === moduleId && isNavItemActive(item, tab, imageTab)
  );
}

export function readLastTool() {
  try {
    const id = window.localStorage.getItem(LAST_TOOL_KEY);
    return TOOL_DESTINATIONS.find((destination) => destination.id === id);
  } catch {
    return undefined;
  }
}

export function isNavItemActive(item: NavItem, activeTab: ToolTab, imageTab: ImageWorkspaceTab): boolean {
  if (item.target.tab !== activeTab) return false;
  return !item.target.imageTab || item.target.imageTab === imageTab;
}
