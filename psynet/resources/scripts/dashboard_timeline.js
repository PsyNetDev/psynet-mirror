$(document).ready(function() {
  const moduleIds = window.timelineModules.modules.map((module) => module.id);
  const moduleElements = new Map();
  const softLimit = document.getElementById('soft-max-experiment-payment');
  const hardLimit = document.getElementById('hard-max-experiment-payment');
  const limitsMessage = document.getElementById('spending-limits-message');
  let hasLimits = false; // whether the form shows the current limits

  moduleIds.forEach((moduleId) => {
    const element = $(
      '<button type="button" class="timeline-module" aria-pressed="false" data-bs-html="true">' +
        '<span class="timeline-module-text">' +
          '<span class="timeline-module-name"></span>' +
          '<span class="timeline-module-counts"></span>' +
        '</span>' +
      '</button>'
    );
    element.find('.timeline-module-name').text(moduleId);
    element.on('click', () => showDetails(moduleId));
    element.on('mouseenter', () => updateTooltip(moduleId));
    element.on('mouseleave', () => element.tooltip('dispose'));
    $('#timeline-modules').append(element);
    moduleElements.set(moduleId, element);
  });

  function showDetails(moduleId) {
    moduleElements.forEach((element, id) => element.attr('aria-pressed', String(id === moduleId)));
    $('#element-details').load('/dashboard/module', { moduleId: moduleId });
  }

  function updateTooltip(moduleId) {
    const element = moduleElements.get(moduleId);
    $.post('/dashboard/module/tooltip', { moduleId: moduleId }, function(html) {
      if (element.is(':hover')) {
        element.tooltip('dispose').tooltip({ title: html, trigger: 'manual' }).tooltip('show');
      }
    });
  }

  function updateSpending(spending) {
    const money = (amount) => spending.currency + amount.toFixed(2);
    const soft = spending.soft_max_experiment_payment;
    const hard = spending.hard_max_experiment_payment;
    const percentage = soft > 0 ? spending.amount_spent / soft * 100 : 100;

    // Only once, so as not to overwrite a limit that is being edited.
    if (!hasLimits) {
      softLimit.value = soft;
      hardLimit.value = hard;
      hasLimits = true;
    }
    $('#spending-text').text(
      `${money(spending.amount_spent)} of ${money(soft)} spent (${percentage.toFixed(1)}%). Hard limit: ${money(hard)}.`
    );
    $('#spending-meter')
      .toggleClass('scarce', percentage >= 80 && percentage < 90)
      .toggleClass('very-scarce', percentage >= 90)
      .children().css('width', Math.min(percentage, 100) + '%');
  }

  function updateModule(moduleId, info) {
    const element = moduleElements.get(moduleId);
    const counts = [
      `${info.started_n_participants} started`,
      info.target_n_participants
        ? `${info.finished_n_participants} of ${info.target_n_participants} finished`
        : `${info.finished_n_participants} finished`,
      `${info.early_exited_n_participants} left early`
    ];
    element.find('.timeline-module-counts').text(counts.join(' · '));
    // Without a target there is nothing to measure progress against.
    if (info.target_n_participants) {
      if (element.find('.dashboard-meter').length === 0) {
        element.append('<span class="dashboard-meter d-block"><div></div></span>');
      }
      element.find('.dashboard-meter > div').css('width', Math.min(info.progress * 100, 100) + '%');
    }
  }

  function update() {
    $.get('/dashboard/module/progress_info', { module_ids: moduleIds }).done(function(data) {
      updateSpending(data.spending);
      moduleIds.forEach((moduleId) => updateModule(moduleId, data[moduleId]));
    });
  }

  $('#change-spending-limits').on('submit', function(event) {
    event.preventDefault();
    if (hardLimit.valueAsNumber < softLimit.valueAsNumber) {
      limitsMessage.textContent = 'The hard limit cannot be lower than the soft limit.';
      return;
    }
    limitsMessage.textContent = 'Saving…';
    $.post('/dashboard/module/update_spending_limits', {
      hard_max_experiment_payment: hardLimit.valueAsNumber,
      soft_max_experiment_payment: softLimit.valueAsNumber
    }).done(function() {
      limitsMessage.textContent = 'Saved.';
      update();
    }).fail(function() {
      limitsMessage.textContent = 'Could not save the limits. Please try again.';
    });
  });

  update();
  setInterval(update, 5000);
});
