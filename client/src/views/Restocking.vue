<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
      <p class="filters-note">{{ t('restocking.filtersNote') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div class="card budget-card">
        <div class="budget-header">
          <label for="budget-slider" class="budget-label">{{ t('restocking.budget') }}</label>
          <span class="budget-value">{{ formatMoney(budget) }}</span>
        </div>
        <input
          id="budget-slider"
          v-model.number="budget"
          type="range"
          min="0"
          :max="maxBudget"
          :step="BUDGET_STEP"
          class="budget-slider"
        />
        <div class="budget-range">
          <span>{{ formatMoney(0) }}</span>
          <span>{{ formatMoney(maxBudget) }}</span>
        </div>
      </div>

      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.selectedItems') }}</div>
          <div class="stat-value">{{ selectedItems.length }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.totalCost') }}</div>
          <div class="stat-value">{{ formatMoney(totalCost) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remaining') }}</div>
          <div class="stat-value">{{ formatMoney(remainingBudget) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.maxLeadTime') }}</div>
          <div class="stat-value">{{ maxLeadTime }} {{ t('restocking.days') }}</div>
        </div>
      </div>

      <div v-if="orderSuccess" class="message success-message">
        {{ t('restocking.success', { orderNumber: orderSuccess }) }}
        <router-link to="/orders">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="orderError" class="message error-message">{{ orderError }}</div>

      <div class="card">
        <div class="card-header card-header-row">
          <h3 class="card-title">{{ t('restocking.recommendations') }}</h3>
          <button
            type="button"
            class="place-order-btn"
            :disabled="selectedItems.length === 0 || submitting || alreadySubmitted"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>
        <div v-if="alreadySubmitted" class="already-submitted-hint">
          {{ t('restocking.alreadySubmitted') }}
        </div>
        <div v-if="recommendations.length === 0" class="empty-note">
          {{ t('restocking.noRecommendations') }}
        </div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.include') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th>{{ t('restocking.table.quantity') }}</th>
                <th>{{ t('restocking.table.unitCost') }}</th>
                <th>{{ t('restocking.table.lineTotal') }}</th>
                <th>{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in recommendations"
                :key="item.item_sku"
                :class="{ excluded: excludedSkus.has(item.item_sku) }"
              >
                <td>
                  <input
                    type="checkbox"
                    :checked="!excludedSkus.has(item.item_sku)"
                    :aria-label="translateProductName(item.item_name)"
                    @change="toggleExcluded(item.item_sku)"
                  />
                </td>
                <td><strong>{{ item.item_sku }}</strong></td>
                <td>{{ translateProductName(item.item_name) }}</td>
                <td>
                  <span :class="['badge', item.trend]">{{ t(`trends.${item.trend}`) }}</span>
                </td>
                <td>{{ item.quantity }}</td>
                <td>{{ formatUnitCost(item.unit_cost) }}</td>
                <td><strong>{{ formatMoney(item.line_total) }}</strong></td>
                <td>{{ item.lead_time_days }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

// Slider granularity and the rounding unit for the slider maximum (USD)
const BUDGET_STEP = 500
const BUDGET_MAX_ROUNDING = 1000

// Lower number = higher priority when sorting recommendations
const TREND_PRIORITY = { increasing: 0, stable: 1, decreasing: 2 }

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const forecasts = ref([])

    // Budget is always held in USD; conversion happens only at display time
    const budget = ref(0)

    // SKUs the user unchecked. Replaced (not mutated) on change so Vue tracks it reliably.
    const excludedSkus = ref(new Set())

    const submitting = ref(false)

    // Key of the last order successfully sent (null until one succeeds)
    const lastSubmittedKey = ref(null)
    const orderSuccess = ref(null)
    const orderError = ref(null)

    const formatMoney = (usd) => formatCurrency(usd, currentCurrency.value)
    const formatUnitCost = (usd) => formatCurrencyWithDecimals(usd, currentCurrency.value, 2)

    // Slider max: cost of covering all forecasted demand, rounded up to the next 1,000
    const maxBudget = computed(() => {
      const full = forecasts.value.reduce((sum, f) => sum + f.forecasted_demand * f.unit_cost, 0)
      return Math.ceil(full / BUDGET_MAX_ROUNDING) * BUDGET_MAX_ROUNDING
    })

    // Growth of forecast relative to current demand; guards against division by zero
    const growthPercent = (f) => {
      if (!f.current_demand) return 0
      return (f.forecasted_demand - f.current_demand) / f.current_demand
    }

    // Recommendation depends ONLY on budget and forecasts (not on exclusions), so
    // toggling a checkbox never redistributes budget and moving the slider keeps exclusions.
    //
    // Algorithm (greedy fill):
    //  1. Sort by trend priority (increasing, stable, decreasing), then by growth
    //     percent descending inside each trend group.
    //  2. Walk the sorted list with the remaining budget. If the full forecasted
    //     quantity fits, take all of it. Otherwise take as many whole units as the
    //     remaining budget affords (floor(remaining / unit_cost)).
    //  3. Keep iterating after a partial fill: later, cheaper items may still fit.
    //  4. Items that end up with 0 units are dropped from the recommendation.
    const recommendations = computed(() => {
      const sorted = [...forecasts.value].sort((a, b) => {
        const byTrend = (TREND_PRIORITY[a.trend] ?? 3) - (TREND_PRIORITY[b.trend] ?? 3)
        if (byTrend !== 0) return byTrend
        return growthPercent(b) - growthPercent(a)
      })

      let remaining = budget.value
      const result = []
      for (const f of sorted) {
        const fullCost = f.forecasted_demand * f.unit_cost
        let quantity = 0
        if (fullCost <= remaining) {
          quantity = f.forecasted_demand
        } else {
          quantity = Math.floor(remaining / f.unit_cost)
        }
        if (quantity > 0) {
          const lineTotal = quantity * f.unit_cost
          remaining -= lineTotal
          result.push({ ...f, quantity, line_total: lineTotal })
        }
      }
      return result
    })

    // Recommended rows that the user has not unchecked
    const selectedItems = computed(() =>
      recommendations.value.filter(i => !excludedSkus.value.has(i.item_sku))
    )

    const totalCost = computed(() =>
      selectedItems.value.reduce((sum, i) => sum + i.line_total, 0)
    )

    // Excluded rows' cost returns here; it is intentionally not given to other items
    const remainingBudget = computed(() => Math.max(0, budget.value - totalCost.value))

    const maxLeadTime = computed(() =>
      selectedItems.value.reduce((max, i) => Math.max(max, i.lead_time_days), 0)
    )

    // Serializes exactly what placeOrder() would send (budget + sku:quantity pairs in
    // recommendation order). Used to detect an identical re-submission.
    const currentOrderKey = computed(() =>
      JSON.stringify({
        budget: budget.value,
        items: selectedItems.value.map(i => `${i.item_sku}:${i.quantity}`)
      })
    )

    // True when the current selection is the order that was just placed. Any change to
    // the slider or a checkbox changes the key and re-enables the button.
    const alreadySubmitted = computed(
      () => lastSubmittedKey.value !== null && lastSubmittedKey.value === currentOrderKey.value
    )

    const toggleExcluded = (sku) => {
      const next = new Set(excludedSkus.value)
      if (next.has(sku)) next.delete(sku)
      else next.add(sku)
      excludedSkus.value = next
    }

    const loadForecasts = async () => {
      try {
        loading.value = true
        error.value = null
        forecasts.value = await api.getDemandForecasts()
        // Start at 50% of max, snapped to the slider step
        budget.value = Math.round((maxBudget.value * 0.5) / BUDGET_STEP) * BUDGET_STEP
      } catch (err) {
        error.value = t('restocking.loadError') + ': ' + err.message
      } finally {
        loading.value = false
      }
    }

    const placeOrder = async () => {
      if (selectedItems.value.length === 0 || submitting.value || alreadySubmitted.value) return
      // Capture before the await so edits made while the request is in flight are not recorded as submitted
      const submittedKey = currentOrderKey.value
      submitting.value = true
      orderSuccess.value = null
      orderError.value = null
      try {
        const order = await api.createRestockOrder({
          budget: budget.value,
          items: selectedItems.value.map(i => ({ sku: i.item_sku, quantity: i.quantity }))
        })
        orderSuccess.value = order.order_number
        // Exclusions are kept on purpose: resetting them would re-check items the user
        // removed and let a second click submit a different order. Only on success is the key stored.
        lastSubmittedKey.value = submittedKey
      } catch (err) {
        // Prefer the server's explanation (e.g. over budget) over a generic message.
        // A 422 carries `detail` as an array of validation objects, so only a string is shown.
        const detail = err.response?.data?.detail
        orderError.value = typeof detail === 'string' ? detail : t('restocking.error')
      } finally {
        submitting.value = false
      }
    }

    onMounted(loadForecasts)

    return {
      t,
      BUDGET_STEP,
      loading,
      error,
      budget,
      maxBudget,
      excludedSkus,
      recommendations,
      selectedItems,
      totalCost,
      remainingBudget,
      maxLeadTime,
      submitting,
      alreadySubmitted,
      orderSuccess,
      orderError,
      formatMoney,
      formatUnitCost,
      translateProductName,
      toggleExcluded,
      placeOrder
    }
  }
}
</script>

<style scoped>
.filters-note {
  color: #94a3b8;
  font-size: 0.813rem;
  margin-top: 0.25rem;
}

.budget-card {
  padding: 1.25rem;
  margin-bottom: 1.5rem;
}

.budget-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 0.75rem;
}

.budget-label {
  color: #64748b;
  font-size: 0.875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.budget-value {
  color: #0f172a;
  font-size: 1.5rem;
  font-weight: 700;
}

.budget-slider {
  width: 100%;
  accent-color: #3b82f6;
}

.budget-range {
  display: flex;
  justify-content: space-between;
  color: #64748b;
  font-size: 0.813rem;
}

.card-header-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.place-order-btn {
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  padding: 0.5rem 1rem;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
}

.place-order-btn:hover:not(:disabled) {
  background: #1e293b;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.message {
  padding: 0.75rem 1rem;
  border-radius: 8px;
  margin-bottom: 1.5rem;
  font-size: 0.875rem;
}

.message a {
  margin-left: 0.5rem;
  color: inherit;
  font-weight: 600;
}

.success-message {
  background: #d1fae5;
  color: #065f46;
  border: 1px solid #a7f3d0;
}

.error-message {
  background: #fee2e2;
  color: #991b1b;
  border: 1px solid #fecaca;
}

.empty-note {
  padding: 1.5rem;
  color: #64748b;
  font-size: 0.875rem;
}

.already-submitted-hint {
  padding: 0.5rem 1.25rem;
  color: #64748b;
  font-size: 0.813rem;
}

tr.excluded td {
  color: #94a3b8;
}
</style>
