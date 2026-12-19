-- CRM: Care has its own pipeline with a re-inspection (Economy = one inspection, Care+ = handover)
alter table app.crm_objects drop constraint if exists crm_objects_kind_check;
alter table app.crm_objects add constraint crm_objects_kind_check check (kind in ('handover','inspection','care'));
update app.crm_objects set kind='care', stage = case stage when 4 then 5 else stage end where kind='inspection' and package='Care';
